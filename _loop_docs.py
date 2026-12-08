#!/usr/bin/env python3
"""Copier migration, after every update's merge (copier.yml): README.md and docs/agents/loop.md follow the loop (#227).

Both files are seeds (`_skip_if_exists`), so an update never merges a template change into them. This script makes
the two changes the loop line's move needs, and only where the file still holds the template's own text:

- README.md: with the loop on, add the `## Engineering loop` section, before `## License` (else at the end, after one
  blank line), when the loop line arrives with this update and the file has no such heading. The line arrives when the
  merged AGENTS.md holds it and the one the project last committed (`git show HEAD:AGENTS.md`) lacks it: a project from
  before the line moved there, or one turning the loop on. So a project that deleted the section, an adopted repo
  whose README is its own, or one that deleted AGENTS.md is never given it. With the loop off, remove the section
  only when all of it, from its heading to the next heading or the end, is the template's text (at the end, with the
  blank line the append put before it); a section the project reworded or extended stays, and the script says so.
  Any other text is the project's and stays.
- docs/agents/loop.md: an earlier release opened it with the loop rule ("Every change that lands as a PR runs the
  `engineering-loop` skill, unless ..."), which now lives in AGENTS.md. Where that paragraph is there exactly as a
  release rendered it (`opt_out: true` or `required: false`), it gives way to the seed's current opening sentence.
  An edited paragraph stays, and the script says so.

The texts come from the template itself: the section from templates/_loop/_readme_section.md.jinja, the line
from templates/_loop/_agents_md_line.md.jinja, the sentence from templates/_loop/agents/loop.md.jinja. Each file keeps
its own line endings (CRLF or LF), and the text added follows them. Idempotent. Run from the project root.

Usage: _loop_docs.py <template root> <loop answer: true|false>
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

HEADING = "## Engineering loop\n"
LICENSE = "## License\n"
OLD_RULE = (
    "Every change that lands as a PR runs the `engineering-loop` skill, unless your personal instructions say "
    "`Engineering loop: off` and `docs/agents/gatekeeper.md` sets `{key}` under `loop`. Its project facts are in "
    "`docs/agents/`.\n\nThe `engineering-loop` skill reads this file at every step but the gate.\n"
)
OLD_KEYS = ("opt_out: true", "required: false")  # the paragraph's two released wordings
OLD_START = "Every change that lands as a PR runs the `engineering-loop` skill"
NEW_START = "The `engineering-loop` skill reads this file at every step but the gate"


def unguarded(template: Path, partial: str) -> str:
    """A loop partial as the template renders it with the loop on: the text inside its `{% if loop %}` guard."""
    text = (template / "templates/_loop" / partial).read_text()
    guard, end = "{% if loop %}", "{% endif %}"
    assert text.startswith(guard) and text.endswith(end), f"{partial}'s guard changed; update _loop_docs.py"
    return text[len(guard) : -len(end)]


def line_arrives(line: str) -> bool:
    """Whether the loop line arrives with this update: the merged AGENTS.md holds it and the one the project last
    committed lacks it. A project that deleted AGENTS.md (it stays deleted on update) has no line to point to: no.
    Unreadable HEAD: no."""
    agents = Path("AGENTS.md")
    if not agents.is_file() or line not in agents.read_bytes().decode("utf-8"):
        return False
    committed = subprocess.run(["git", "show", "HEAD:AGENTS.md"], capture_output=True, text=True, check=False)
    if committed.returncode:
        # no AGENTS.md in HEAD (the project had none) means the line arrives; no repository, or no HEAD, says nothing
        return "does not exist in" in committed.stderr or "exists on disk, but not in" in committed.stderr
    return line not in committed.stdout


def loop_opening(template: Path) -> str:
    """The seed's current opening sentence, the line that replaces the old rule."""
    for line in (template / "templates/_loop/agents/loop.md.jinja").read_text().splitlines(keepends=True):
        if line.startswith(NEW_START):
            return line
    raise SystemExit("_loop_docs.py: loop.md.jinja has no opening sentence to read")


HEADING_LINE = re.compile(r"#{1,6} ")


def read(path: Path) -> tuple[str, str]:
    """The file's text with its own line endings kept, and its convention (CRLF when it has any, else LF)."""
    text = path.read_bytes().decode("utf-8")
    return text, "\r\n" if "\r\n" in text else "\n"


def write(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def section_span(lines: list[str]) -> tuple[int, int] | None:
    """Where the Engineering loop section is: from its heading line to the next heading line, or the end."""
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == HEADING.rstrip("\n")]
    if not starts:
        return None
    first = starts[0]
    after = next((i for i in range(first + 1, len(lines)) if HEADING_LINE.match(lines[i])), len(lines))
    return first, after


def sync_readme(path: Path, section: str, line: str, loop: bool) -> None:
    """Add the section (loop on, line arriving, no such heading) or remove it (loop off, exactly the template's)."""
    if not path.is_file():
        return
    text, eol = read(path)
    block = section.replace("\n", eol)  # heading, blank, paragraph, blank: as the template renders it
    tail = block[: -len(eol)]  # the same block at the end of a file, with no blank line after it
    lines = text.splitlines(keepends=True)
    span = section_span(lines)
    if loop and span is None and line_arrives(line):
        licence = [i for i, entry in enumerate(lines) if entry.rstrip("\r\n") == LICENSE.rstrip("\n")]
        if licence:
            at = licence[-1]
            updated = "".join(lines[:at]) + block + "".join(lines[at:])
        else:  # at the end: one blank line before it, which removal takes back, and no blank line after it
            body = text if text.endswith(("\n", "\r")) or not text else text + eol
            updated = body + eol + tail
        write(path, updated)
        print("  → README.md gains the Engineering loop section")
    elif not loop and span is not None:
        first, after = span
        found = "".join(lines[first:after])
        before, rest = "".join(lines[:first]), "".join(lines[after:])
        if rest and found == block:
            write(path, before + rest)
            print("  → README.md drops the Engineering loop section")
        elif not rest and found in (block, tail):
            # the section ends the file: take back the one blank line the append put before it too
            write(path, before[: -len(eol)] if before.endswith(eol + eol) else before)
            print("  → README.md drops the Engineering loop section")
        else:
            print("  → README.md's Engineering loop section is the project's own wording: left as it is; remove it by hand")


def sync_loop_md(path: Path, opening: str) -> None:
    if not path.is_file():
        return
    text, eol = read(path)
    for key in OLD_KEYS:
        old = OLD_RULE.format(key=key).replace("\n", eol)
        if old in text:
            write(path, text.replace(old, opening.replace("\n", eol), 1))
            print("  → docs/agents/loop.md drops the loop rule, which AGENTS.md now holds")
            return
    if OLD_START in text:
        print("  → docs/agents/loop.md's loop rule is the project's own wording: left as it is. AGENTS.md now holds "
              "the loop line; remove the rule from loop.md by hand")


def main() -> None:
    template, answer = Path(sys.argv[1]), sys.argv[2].strip().lower()
    if answer not in ("true", "false"):
        raise SystemExit(f"_loop_docs.py: the loop answer is true or false, not {sys.argv[2]!r}")
    line = unguarded(template, "_agents_md_line.md.jinja").strip()
    sync_readme(Path("README.md"), unguarded(template, "_readme_section.md.jinja"), line, answer == "true")
    sync_loop_md(Path("docs/agents/loop.md"), loop_opening(template))


if __name__ == "__main__":
    main()
