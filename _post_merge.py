#!/usr/bin/env python3
"""Copier migration (copier.yml), after every update's merge (#265). Run with copier's own Python, from the project root.

Copier refuses to update a repository with any change or untracked file, so HEAD is the project as it was before the
update, and every difference from it is the update's. This does two jobs with that:

- **Keep the seeds.** Copier deletes each file the old render had and the new one lacks, by name, without checking
  `_skip_if_exists`: answering `include_example=false` deletes the committed starter code, `include_ci=false` a
  committed ci.yml. Each file HEAD tracks, that is now missing, and that a `_skip_if_exists` pattern of copier.yml
  covers (rendered with the project's answers and matched as copier matches them) goes back to HEAD's copy. The loop's
  seeds are patterns only while the loop is on, so turning it off still removes them. HEAD's .apm/instructions goes
  back too (#182): no template renders it any more, so what is there is a compiled project's own instructions.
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
        subprocess.run(["git", "checkout", "-q", "HEAD", "--", *gone], check=True)
    return gone


# ---- TOML -------------------------------------------------------------------------------------------------------

# A key as TOML writes it (bare, "basic" or 'literal'), and a dotted one: `tasks."lint:x"`.
KEY = r"""(?:[A-Za-z0-9_-]+|"(?:[^"\\]|\\.)*"|'[^']*')"""
DOTTED = rf"{KEY}(?:\s*\.\s*{KEY})*"
HEADER = re.compile(rf"\s*(\[\[?)\s*({DOTTED})\s*\]\]?\s*(?:#.*)?")
ASSIGNMENT = re.compile(rf"\s*({DOTTED})\s*=")


def duplicates(text: str) -> list[str]:
    """Each table declared twice and each key set twice in one table, as the file writes them, in its order. A line
    inside a multi-line string is text, not a key."""
    found: list[str] = []
    tables: set[str] = set()
    table, keys = "the top level", set()
    in_string = False
    for line in text.splitlines():
        delimiters = line.count('"""') + line.count("'''")
        if in_string:
            in_string = delimiters % 2 == 0
            continue
        if header := HEADER.fullmatch(line):
            table, keys = f"[{header.group(2)}]", set()
            if header.group(1) == "[":  # each [[entry]] of an array is a table of its own
                if table in tables:
                    found.append(f"table {table} is declared twice")
                tables.add(table)
        elif assignment := ASSIGNMENT.match(line):
            key = re.sub(r"\s*\.\s*", ".", assignment.group(1))
            if key in keys:
                found.append(f"{table} sets {key} twice")
            keys.add(key)
        in_string = delimiters % 2 == 1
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


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    if kept := keep_seeds(Path(argv[1])):
        print(f"  → kept {', '.join(kept)}, which the project committed: copier deletes a file the new render lacks")
    if problems := check_toml():
        for problem in problems:
            print(f"_post_merge.py: {problem}", file=sys.stderr)
        print("_post_merge.py: the update stopped here, with the merge in the working tree; nothing runs mise until "
              "each file is fixed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
