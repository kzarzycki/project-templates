#!/usr/bin/env python3
"""Copier migration (copier.yml), after every update's merge (#265). Run with copier's own Python, from the project root.

Copier refuses to update a repository with any change or untracked file, so HEAD is the project as it was before the
update, and every difference from it is the update's. This does these jobs with that:

- **Keep the seeds.** Copier deletes each file the old render had and the new one lacks, by name, without checking
  `_skip_if_exists`: answering `include_example=false` deletes the committed starter code, `include_ci=false` a
  committed ci.yml. Each file HEAD tracks, that is now missing, and that a `_skip_if_exists` pattern of copier.yml
  covers (rendered with the project's answers and matched as copier matches them) goes back to HEAD's copy. The loop's
  seeds are patterns only while the loop is on, so turning it off still removes them. HEAD's .apm/instructions goes
  back too (#182): no template renders it any more, so what is there is a compiled project's own instructions.
- **Skip a seed nothing reads.** A .github/check-paths.yml the update adds is removed again when HEAD keeps its own
  ci.yml and HEAD's mise.toml has no `ci:parts` task, the only reader of the file (#303).
- **Merge the cloud environment's hosts.** The project's `.claude/claude-cloud-environment.json` keeps its own hosts,
  `network.access` and every other key; the template's `allowed_hosts` and `variables` are added to them, where the merge would drop
  the project's entries or stop on a conflict (#312). A host the template drops later stays in the project's list.
- **Keep files-or-repo where the project calls it, and name what no longer exists.** The linters moved from `lint:` tasks
  to pre-commit's own hooks, so the template no longer ships scripts/files-or-repo and the merge deletes it. A project
  whose own tasks or hooks still call it gets HEAD's copy back. A mise config or workflow that names a `lint:` task
  that is gone, or sets LINT_JSON_SKIP, which nothing reads now, is named with what replaces it.
- **Check the merged TOML.** Each TOML file the merge modified must parse (a file the update adds is the template's
  render). A key set twice in one table, or a table
  declared twice, stops the update even where the two lines are the same, naming the file, the table and each key: the
  merge keeps the project's line beside the template's without a conflict marker, and only the owner knows which pin
  is meant. Nothing is dropped; a file with copier's conflict markers is left to the owner, who resolves it anyway.

Exits 1, with the reason on stderr, when a TOML file needs the owner. Idempotent. (Its name holds neither `before` nor
`after`: copier 9.17 reads a migration command holding either word as its legacy form.)

Usage: _post_merge.py <template root>
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

# A compiled project's instructions (#182): the template rendered them once, so copier deletes them as its own.
KEPT = (".apm/instructions/",)
MARKERS = ("<<<<<<< ", ">>>>>>> ")


def git(*arguments: str) -> str:
    return subprocess.run(["git", *arguments], capture_output=True, text=True, check=True).stdout


def restore(*paths: str) -> None:
    """HEAD's copy of each path, with no hook: git takes the post-checkout hook's exit status, and pre-commit's refuses
    to run while the update leaves .pre-commit-config.yaml unstaged."""
    git("-c", "core.hooksPath=/dev/null", "checkout", "-q", "HEAD", "--", *paths)


def answers() -> dict[str, Any]:
    import yaml  # copier's own Python has PyYAML and Jinja2

    path = Path(".copier-answers.yml")
    found = yaml.safe_load(path.read_text()) if path.is_file() else None
    return found if isinstance(found, dict) else {}


def seed_matcher(root: Path):
    """copier.yml's `_skip_if_exists`, each pattern rendered with the answers, matched as copier matches it."""
    import jinja2.sandbox
    import pathspec
    import yaml

    config = yaml.safe_load((root / "copier.yml").read_text())
    env, given = jinja2.sandbox.SandboxedEnvironment(), answers()  # a pattern names only questions the project answered
    patterns = [env.from_string(pattern).render(given) for pattern in config.get("_skip_if_exists", [])]
    kind = "gitignore" if int(pathspec.__version__.split(".")[0]) >= 1 else "gitwildmatch"  # copier's own choice
    return pathspec.PathSpec.from_lines(kind, patterns).match_file


def keep_seeds(root: Path) -> list[str]:
    """HEAD's copy of each tracked seed the merge deleted; the paths put back."""
    seed = seed_matcher(root)
    gone = [path for path in git("ls-tree", "-r", "-z", "--name-only", "HEAD").split("\0")
            if path and not Path(path).exists() and not Path(path).is_symlink()
            and (seed(path) or path.startswith(KEPT))]
    if gone:
        restore(*gone)
    return gone


# ---- TOML -------------------------------------------------------------------------------------------------------

# tomllib's errors for a key or a table set twice; each says where it stopped, at the end of the second one.
OVERWRITE = re.compile(r"Cannot overwrite a value \(at line (\d+), column \d+\)")
REDECLARE = re.compile(r"Cannot declare (\(.*\)) twice \(at line (\d+), column \d+\)")
MARK = "__post_merge_duplicate_{}__"


def toml_name(parts: tuple[str, ...]) -> str:
    """A key path as TOML writes it: bare where it can be, quoted where it must (`tasks."lint:x"`)."""
    return ".".join(part if re.fullmatch(r"[A-Za-z0-9_-]+", part) else json.dumps(part) for part in parts)


def walk(data: Any) -> tuple[str, ...]:
    """The key path of a document holding one key, down to its first value that isn't a lone table."""
    path: list[str] = []
    while isinstance(data, dict) and len(data) == 1:
        key, data = next(iter(data.items()))
        path.append(key)
    return tuple(path)


def key_of(line: str) -> tuple[str, ...] | None:
    """The key a `key = value` line sets, as TOML reads it (its value may be an inline table), or None for a header."""
    for at, char in enumerate(line):
        if char == "=":
            try:
                return walk(tomllib.loads(f"{line[:at]}= 0"))
            except tomllib.TOMLDecodeError:
                continue  # an `=` inside a quoted key
    return None


def find(data: Any, key: str, path: tuple[str, ...] = ()) -> tuple[str, ...] | None:
    """The table path holding `key`, entries of an array of tables named by the array."""
    if isinstance(data, list):
        return next((found for item in data if (found := find(item, key, path)) is not None), None)
    if not isinstance(data, dict):
        return None
    if key in data:
        return path
    return next((found for name, value in data.items() if (found := find(value, key, (*path, name))) is not None), None)


def duplicates(text: str) -> list[str]:
    """Each key set twice in one table and each table declared twice, as tomllib reads them: its errors find each one,
    so quoting, dotted keys, comments and multi-line strings read as TOML reads them. Each one found is set aside under
    a key or table name of its own, and the file read again, until it parses or fails for another reason. In the order
    tomllib meets them, which is the file's."""
    lines, found = text.split("\n"), []
    renamed: dict[str, tuple[str, ...]] = {}  # each table set aside, by the name it stands in for

    def shown(table: tuple[str, ...] | None) -> str:
        table = (*renamed[table[0]], *table[1:]) if table and table[0] in renamed else table
        return f"[{toml_name(table)}]" if table else "the top level"

    for _ in range(len(lines)):
        try:
            tomllib.loads("\n".join(lines))
            break
        except tomllib.TOMLDecodeError as failure:
            message = str(failure)
        if twice := REDECLARE.fullmatch(message):
            row, path = int(twice.group(2)) - 1, ast.literal_eval(twice.group(1))
            lines[row], renamed[MARK.format(row)] = f"[{MARK.format(row)}]", path
            found.append(f"table [{toml_name(path)}] is declared twice")
            continue
        if not (value := OVERWRITE.fullmatch(message)):
            break  # tomllib's message, which the caller prints, names the rest
        end = int(value.group(1)) - 1
        for start in range(end, -1, -1):  # the statement that ends there: the fewest lines that parse alone
            try:
                tomllib.loads("\n".join(lines[start : end + 1]))
                break
            except tomllib.TOMLDecodeError:
                continue
        else:
            break
        if (key := key_of(lines[start])) is None:  # a table header naming a key its parent table already set
            path = walk(tomllib.loads(lines[start]))
            lines[start], renamed[MARK.format(start)] = f"[{MARK.format(start)}]", path
            found.append(f"{shown(path[:-1])} sets {toml_name(path[-1:])} twice")
            continue
        lines[start : end + 1] = [f"{MARK.format(start)} = 0"]
        # the lines before it parsed, so they and the marker in its place tell the table it sits in
        table = find(tomllib.loads("\n".join(lines[: start + 1])), MARK.format(start))
        found.append(f"{shown(table)} sets {toml_name(key)} twice")
    return found


def check_toml() -> list[str]:
    """What stops the update: each TOML file the merge changed that doesn't parse, with each key or table it sets twice.
    A file the update adds is the template's own render, so only a changed one is read."""
    problems = []
    for name in sorted(git("diff", "--name-only", "-z", "--diff-filter=M", "HEAD").split("\0")):
        if not name.endswith(".toml"):
            continue
        text = Path(name).read_text(errors="replace")
        if any(line.startswith(MARKERS) for line in text.splitlines()):
            continue  # copier's conflict: the owner resolves it
        try:
            tomllib.loads(text)
            continue
        except tomllib.TOMLDecodeError as failure:
            problem = f"{name} is not valid TOML: {failure}"
        if found := duplicates(text):
            problem += (f"; the merge set these twice: {'; '.join(found)}. Keep one of each, the project's or the "
                        "template's, then commit")
        problems.append(problem)
    return problems


# ---- check-paths.yml --------------------------------------------------------------------------------------------

CHECK_PATHS = Path(".github/check-paths.yml")


def at_head(path: str) -> str | None:
    """HEAD's copy of `path`, or None where HEAD doesn't track it."""
    done = subprocess.run(["git", "show", f"HEAD:{path}"], capture_output=True, text=True, check=False)
    return done.stdout if done.returncode == 0 else None


def drop_unread_check_paths() -> bool:
    """Remove the .github/check-paths.yml this update added when the project's CI never reads it (#303); whether it did.

    Only `mise run ci:parts`, from the plan job of the template's CI, reads the file. A project that keeps its own ci.yml
    (a seed) and whose mise.toml at HEAD has no `ci:parts` task has no such job, so the file would be dead config that
    looks like it filters CI. Kept wherever that can't be told: HEAD tracks the file, HEAD has no ci.yml (the update
    writes the template's, which reads it), or HEAD's mise.toml is missing or doesn't parse."""
    if not CHECK_PATHS.is_file() or at_head(str(CHECK_PATHS)) is not None:
        return False
    mise = at_head("mise.toml")
    if at_head(".github/workflows/ci.yml") is None or mise is None:
        return False
    try:
        tasks = tomllib.loads(mise).get("tasks")
    except tomllib.TOMLDecodeError:
        return False
    if isinstance(tasks, dict) and "ci:parts" in tasks:
        return False
    CHECK_PATHS.unlink()
    return True


# ---- claude-cloud-environment.json -------------------------------------------------------------------------------

CLOUD_ENVIRONMENT = Path(".claude/claude-cloud-environment.json")
TEMPLATE_CLOUD_ENVIRONMENT = "templates/_base/_claude_cloud_environment.json"


def hosts_of(document: Any) -> list[str]:
    network = document.get("network") if isinstance(document, dict) else None
    hosts = network.get("allowed_hosts") if isinstance(network, dict) else None
    return [host for host in hosts if isinstance(host, str)] if isinstance(hosts, list) else []


def merge_cloud_environment(root: Path) -> bool:
    """Put HEAD's `.claude/claude-cloud-environment.json` back with the template's allowed_hosts added to its own
    (#312); whether the file changed. Left alone where HEAD doesn't track it, the update removed it, or either side
    isn't a JSON object: the merge's own result stands there."""
    own = at_head(str(CLOUD_ENVIRONMENT))
    if own is None or not CLOUD_ENVIRONMENT.is_file():
        return False
    try:
        project, template = json.loads(own), json.loads((root / TEMPLATE_CLOUD_ENVIRONMENT).read_text())
    except (json.JSONDecodeError, OSError):
        return False
    if not isinstance(project, dict) or not isinstance(template, dict):
        return False
    network = project.setdefault("network", {})
    if not isinstance(network, dict):
        return False
    have = hosts_of(project)
    network["allowed_hosts"] = [*have, *(host for host in dict.fromkeys(hosts_of(template)) if host not in have)]
    own_variables, variables = project.get("variables", {}), template.get("variables", {})
    if isinstance(own_variables, dict) and isinstance(variables, dict):
        project["variables"] = {**variables, **own_variables}  # the project's value wins
    try:
        if json.loads(CLOUD_ENVIRONMENT.read_text()) == project:
            return False  # the merge already holds all of it, in the template's own layout
    except json.JSONDecodeError:
        pass  # copier's conflict markers: the merged text below replaces it
    text = json.dumps(project, indent=2) + "\n"
    CLOUD_ENVIRONMENT.write_text(text)
    return True


# ---- the lint: tasks that became pre-commit hooks ----------------------------------------------------------------

FILES_OR_REPO = ("scripts/files-or-repo", "Scripts/files-or-repo")
# Each lint: task the template once rendered and dropped, and the pre-commit hook that replaced it.
HOOK_OF = {
    "eof": "end-of-file-fixer", "whitespace": "trailing-whitespace", "yaml": "check-yaml", "toml": "check-toml",
    "json": "check-json", "merge-conflict": "check-merge-conflict", "large-files": "check-added-large-files",
    "env": "env-untracked", "gitleaks": "gitleaks", "detect-secrets": "detect-secrets", "actionlint": "actionlint",
    "zizmor": "zizmor", "ghalint": "ghalint", "symlinks": "check-symlinks", "ruff": "ruff-check",
    "ruff-format": "ruff-format", "biome": "biome-check", "spotless": "spotless", "markdownlint": "markdownlint",
    "sqlfluff": "sqlfluff-fix", "terraform-fmt": "terraform-fmt", "tflint": "tflint",
}


def callers() -> dict[str, str]:
    """The files that can call a task or script of the template's, as the merge left them: name and text."""
    found = {}
    for pattern in ("*mise*.toml", ".mise/**/*.toml", ".config/mise/**/*.toml", ".github/workflows/*.y*ml",
                    ".pre-commit-config.yaml", ".gatekeeper.yml", "[sS]cripts/**/*"):
        for path in Path().glob(pattern):
            if path.is_file() and str(path) not in FILES_OR_REPO:
                found[str(path)] = path.read_text(errors="replace")
    # a script of the project's can live anywhere: any tracked file that names one, prose aside
    grep = ["git", "grep", "-zlIE", r"[sS]cripts/files-or-repo|mise .*lint:|LINT_JSON_SKIP|APM_MANAGED",
            "--", ".", ":!*.md", ":!*.mdx"]
    done = subprocess.run(grep, capture_output=True, text=True, check=False)  # exit 1 is "no match"
    for name in filter(None, done.stdout.split("\0")):
        if name not in FILES_OR_REPO and Path(name).is_file():
            found[name] = Path(name).read_text(errors="replace")
    return found


def defined_tasks(files: dict[str, str]) -> set[str]:
    """Each lint: task a `[tasks."lint:x"]` header still defines, the project's own or one it kept."""
    return {name for text in files.values() for name in re.findall(r"""(?m)^\[tasks\.["']lint:([\w-]+)["']\]""", text)}


def lint_leftovers() -> list[str]:
    """One line per thing of the project's that still leans on a lint: task or script the template dropped."""
    files, said = callers(), []
    for script in FILES_OR_REPO:
        users = sorted(name for name, text in files.items() if script in text)
        if users and not Path(script).exists() and at_head(script) is not None:
            restore(script)
            said.append(f"kept {script}, which {', '.join(users)} calls: the template no longer ships it, so it is the "
                        "project's now; pre-commit's `files` and `exclude` do its job")
    defined = defined_tasks(files)
    for name, text in sorted(files.items()):
        gone = sorted({task for task in re.findall(r"(?<![\w:-])lint:([\w-]+)", text) if task in HOOK_OF} - defined)
        if gone:
            named = ", ".join(f"lint:{task} (now the hook {HOOK_OF[task]})" for task in gone)
            # a conflict shows the template's own old lines beside the new ones, so the names may be only those
            where = " has a conflict whose lines name" if "<<<<<<< " in text else " names"
            said.append(f"{name}{where} {named}: run a hook with `pre-commit run <hook> --all-files`")
        if "LINT_JSON_SKIP" in text:
            said.append(f"{name} names LINT_JSON_SKIP, which nothing reads now: move its pattern to `exclude` of the hook "
                        "check-json in .pre-commit-config.yaml")
        if "APM_MANAGED" in text and not any(re.search(r"(?m)^APM_MANAGED\s*=", other) for other in files.values()):
            said.append(f"{name} names APM_MANAGED, which the template no longer sets: set it under [env] in mise.toml to "
                        r"'^(\.agents|\.claude|\.codex)/', or a fixer of yours rewrites the files APM deployed")
    return said


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    if kept := keep_seeds(Path(argv[1])):
        print(f"  → kept {', '.join(kept)}, which the project committed: copier deletes a file the new render lacks")
    if drop_unread_check_paths():
        print(f"  → skipped {CHECK_PATHS}: mise.toml has no ci:parts task, so the project's own CI never reads it")
    if merge_cloud_environment(Path(argv[1])):
        print(f"  → merged the template's allowed_hosts into {CLOUD_ENVIRONMENT}, keeping the project's hosts and settings")
    for line in lint_leftovers():
        print(f"  → {line}")
    if problems := check_toml():
        for problem in problems:
            print(f"_post_merge.py: {problem}", file=sys.stderr)
        print("_post_merge.py: the update stopped here, with the merge in the working tree; nothing runs mise until "
              "each file is fixed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
