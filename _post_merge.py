#!/usr/bin/env python3
"""Copier migration (copier.yml), after every update's merge (#265). Run with copier's own Python, from the project root.

Copier refuses to update a repository with any change or untracked file, so HEAD is the project as it was before the
update, and every difference from it is the update's. This does two jobs with that:

- **Keep the seeds.** Copier deletes each file the old render had and the new one lacks, by name, without checking
  `_skip_if_exists`: answering `include_example=false` deletes the committed starter code, `include_ci=false` a
  committed ci.yml. Each file HEAD tracks, that is now missing, and that a `_skip_if_exists` pattern of copier.yml
  covers (rendered with the project's answers and matched as copier matches them) goes back to HEAD's copy. So does
  .apm/instructions (#182), which no template renders any more: a compiled project's own instructions.
- **Check the merged TOML.** Each TOML file the update changed must parse. A key set twice in one table, or a table
  declared twice, stops the update even where the two lines are the same, naming the file, the table and each key: the
  merge keeps the project's line beside the template's without a conflict marker, and only the owner knows which pin
  is meant. Nothing is dropped; a file with copier's conflict markers is left to the owner, who resolves it anyway.

Exits 1, with the reason on stderr, when a TOML file needs the owner. Idempotent. (Its name holds neither `before` nor
`after`: copier 9.17 reads a migration command holding either word as its legacy form.)

Usage: _post_merge.py <template root>
"""

from __future__ import annotations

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
    context = {key: value["default"] for key, value in config.items()
               if not key.startswith("_") and isinstance(value, dict) and isinstance(value.get("default"), str)
               and "{" not in value["default"]}
    context.update(answers())
    env = jinja2.sandbox.SandboxedEnvironment()
    patterns = [env.from_string(pattern).render(context) for pattern in config.get("_skip_if_exists", [])]
    kind = "gitignore" if int(pathspec.__version__.split(".")[0]) >= 1 else "gitwildmatch"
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

KEY = re.compile(r"""[A-Za-z0-9_-]+|"(?:[^"\\]|\\.)*"|'[^']*'""")
# a one-line string, blanked before the brackets of a multi-line array or inline table are counted
STRING = re.compile(r""""(?:[^"\\]|\\.)*"|'[^']*'""")


def key_path(text: str) -> tuple[str, ...] | None:
    """A dotted key as its parts (`tasks."lint:x"` is ("tasks", "lint:x")), or None where `text` is no key."""
    parts, rest = [], text.strip()
    while True:
        match = KEY.match(rest)
        if match is None:
            return None
        part = match.group(0)
        parts.append(json.loads(part) if part[0] == '"' else part.strip("'"))
        rest = rest[match.end():].lstrip()
        if not rest:
            return tuple(parts)
        if rest[0] != ".":
            return None
        rest = rest[1:].lstrip()


def code(line: str, quote: str | None) -> tuple[str, str | None]:
    """The line with its comment cut and each multi-line string's text blanked, and the multi-line string still open
    at its end."""
    out, i = [], 0
    while i < len(line):
        if quote:
            end = line.find(quote, i)
            if end < 0:
                return "".join(out), quote
            i, quote = end + 3, None
            out.append('""')
            continue
        char = line[i]
        if char == "#":
            break
        if line.startswith(('"""', "'''"), i):
            quote, i = line[i:i + 3], i + 3
            continue
        if char in "\"'":
            end, j = None, i + 1
            while j < len(line):
                if char == '"' and line[j] == "\\":
                    j += 2
                    continue
                if line[j] == char:
                    end = j
                    break
                j += 1
            out.append(line[i:(end if end is not None else len(line)) + 1])
            i = (end if end is not None else len(line)) + 1
            continue
        out.append(char)
        i += 1
    return "".join(out), quote


def duplicates(text: str) -> list[str]:
    """Each table declared twice and each key set twice in one table, in the order the file has them."""
    tables: set[tuple[str, ...]] = set()
    keys: dict[tuple[str, ...], set[tuple[str, ...]]] = {(): set()}
    found: list[str] = []
    table: tuple[str, ...] = ()
    shown = "the top level"  # the table as the file names it
    quote, depth = None, 0
    for line in text.splitlines():
        stripped, quote_after = code(line, quote)
        if quote is None and depth == 0:
            stripped = stripped.strip()
            header = re.fullmatch(r"(\[\[?)(.*?)(\]\]?)", stripped)
            if header:
                path = key_path(header.group(2))
                if path is not None:
                    table, shown = path, f"[{header.group(2).strip()}]"
                    if header.group(1) == "[[":
                        keys[table] = set()  # each array entry is a table of its own
                    elif table in tables:
                        found.append(f"table {shown} is declared twice")
                    else:
                        tables.add(table)
                        keys.setdefault(table, set())
                depth = 0
                quote = quote_after
                continue
            if "=" in stripped:
                path = key_path(stripped.split("=", 1)[0])
                if path is not None:
                    if path in keys.setdefault(table, set()):
                        found.append(f"{shown} sets {stripped.split('=', 1)[0].strip()} twice")
                    keys[table].add(path)
                    stripped = stripped.split("=", 1)[1]
        bare = STRING.sub('""', stripped)
        depth += sum(bare.count(c) for c in "[{") - sum(bare.count(c) for c in "]}")
        depth = max(depth, 0)
        quote = quote_after
    return found


def check_toml() -> list[str]:
    """What stops the update: each changed TOML file that doesn't parse, or sets a key or a table twice."""
    changed = set(git("diff", "--name-only", "-z", "--diff-filter=d", "HEAD").split("\0"))
    changed |= set(git("ls-files", "-z", "--others", "--exclude-standard").split("\0"))
    problems = []
    for name in sorted(path for path in changed if path.endswith(".toml") and Path(path).is_file()):
        text = Path(name).read_text(errors="replace")
        if any(line.startswith(MARKERS) for line in text.splitlines()):
            continue  # copier's conflict: the owner resolves it
        found = duplicates(text)
        try:
            tomllib.loads(text)
            error = None
        except tomllib.TOMLDecodeError as failure:
            error = str(failure)
        if found:
            problems.append(f"{name}: the merge set these twice: {'; '.join(found)}. Keep one of each, the project's or "
                            "the template's, then commit")
        elif error:
            problems.append(f"{name} is not valid TOML: {error}")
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
