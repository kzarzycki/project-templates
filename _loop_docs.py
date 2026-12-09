#!/usr/bin/env python3
"""Copier migration, after every update's merge (copier.yml): README.md and docs/agents/loop.md follow the loop (#227).

Both files are seeds (`_skip_if_exists`), so an update never merges a template change into them. This script makes
the two changes the loop line's move needs, and only where the file still holds the template's own text:

- README.md: with the loop on, add the `## Engineering loop` section when the loop line arrives with this update and
  the file has no Engineering loop heading. The line arrives when the merged AGENTS.md holds it and the one the
  project last committed (`git show HEAD:AGENTS.md`) lacks it: a project from before the line moved there, or one
  turning the loop on. So a project that deleted the section, an adopted repo whose README is its own, or one that
  deleted AGENTS.md is never given it. The section goes before the first License heading, else at the end. With the
  loop off, remove the section only when all of it, from its heading to the next heading or the end, is the
  template's text, whatever its line endings; a section the project reworded or extended stays, and the script
  says so. Any other text is the project's and stays.
  Headings are CommonMark's: ATX (`## Text`) and setext (a paragraph underlined with `===` or `---`, named by the
  whole paragraph), never a line inside fenced code (``` or ~~~, closed only by the same character at least as long;
  an unclosed fence runs to the end). A setext Engineering loop heading is the project's own section: kept, with a
  note. A setext heading bounds the section as an ATX one does.
  Loop on then off gives the file back byte for byte: the append adds one blank line, in the file's last line ending,
  before the section and none after it, and a file with no final newline (or an empty one) gets a section with none
  either, so removal knows what to take back. One case stays normalized: if the file had no final newline and a
  formatter later gave the appended section one, removal can't tell, and the file comes back with a final newline.
- docs/agents/loop.md: an earlier release opened it with the loop rule ("Every change that lands as a PR runs the
  `engineering-loop` skill, unless ..."), which now lives in AGENTS.md. Where loop.md's opening paragraph, the lines
  right after its title, is that rule exactly as a release rendered it (`opt_out: true` or `required: false`), it
  gives way to the seed's current opening sentence. An edited opening stays, and the script says so; a copy of the
  rule anywhere else in the file (a quote, a later section) is the project's text and is not touched.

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


ATX = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)$")
UNDERLINE = re.compile(r" {0,3}(?:=+|-+)[ \t]*$")
LICENSE_TEXT = LICENSE.rstrip("\n")
HEADING_TEXT = HEADING.rstrip("\n")


def read(path: Path) -> tuple[str, str]:
    """The file's text with its own line endings kept, and its convention (CRLF when it has any, else LF)."""
    text = path.read_bytes().decode("utf-8")
    return text, "\r\n" if "\r\n" in text else "\n"


def write(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def bare(line: str) -> str:
    return line.rstrip("\r\n")


def last_eol(text: str) -> str:
    return "\r\n" if text.endswith("\r\n") else "\n" if text.endswith(("\n", "\r")) else ""


def fenced(lines: list[str]) -> list[bool]:
    """Which lines are fenced code (the fences included), by CommonMark's rule: a fence of three or more backticks or
    tildes, indented at most three spaces, closes only on a line of the same character, at least as long, with only
    blanks after it; an unclosed fence runs to the end. A backtick fence's info string holds no backtick."""
    inside, marks = None, []
    for line in lines:
        found = FENCE.match(bare(line))
        if inside is None:
            if found and not (found[1][0] == "`" and "`" in found[2]):
                inside = found[1]
                marks.append(True)
                continue
            marks.append(False)
        else:
            marks.append(True)
            if found and found[1][0] == inside[0] and len(found[1]) >= len(inside) and not found[2].strip():
                inside = None
    return marks


class Outline:
    """A Markdown file's headings outside fenced code, each by the index of its first line: ATX ones (`## Text`) and
    setext ones, whose text is the whole paragraph above an `===` or `---` underline (CommonMark), with that text."""

    def __init__(self, lines: list[str]) -> None:
        code = fenced(lines)
        self.atx = [i for i, line in enumerate(lines) if not code[i] and ATX.match(bare(line))]
        self.setext: list[tuple[int, str]] = []
        for i in range(1, len(lines)):
            above = bare(lines[i - 1])
            if code[i] or code[i - 1] or not UNDERLINE.match(bare(lines[i])) or not above.strip():
                continue
            if ATX.match(above) or UNDERLINE.match(above):
                continue
            first = i - 1  # back to the paragraph's first line: no blank, heading, underline or fence above it
            while first > 0 and bare(lines[first - 1]).strip() and not code[first - 1] and not ATX.match(
                    bare(lines[first - 1])) and not UNDERLINE.match(bare(lines[first - 1])):
                first -= 1
            self.setext.append((first, " ".join(bare(entry).strip() for entry in lines[first:i])))
        self.lines = lines

    def atx_named(self, text: str) -> list[int]:
        return [i for i in self.atx if bare(self.lines[i]).rstrip() == text]

    def setext_named(self, text: str) -> list[int]:
        return [first for first, name in self.setext if name == text]

    def starts(self) -> list[int]:
        """Every heading's first line, in order."""
        return sorted(self.atx + [first for first, _ in self.setext])


def same(found: str, wanted: str) -> bool:
    """Whether two texts hold the same lines, whatever their line endings (CRLF or LF)."""
    return found.replace("\r\n", "\n") == wanted


def sync_readme(path: Path, section: str, line: str, loop: bool) -> None:
    """Add the section (loop on, line arriving, no such heading) or remove it (loop off, exactly the template's)."""
    if not path.is_file():
        return
    text, eol = read(path)
    lines = text.splitlines(keepends=True)
    outline = Outline(lines)
    title = outline.setext_named(HEADING_TEXT.removeprefix("## "))
    heading = outline.atx_named(HEADING_TEXT)
    tail = section[:-1]  # the section at the end of a file: no blank line after it
    if loop and not heading and line_arrives(line):
        if title:
            print("  → README.md has its own (underlined) Engineering loop heading: left as it is")
            return
        licence = sorted(outline.atx_named(LICENSE_TEXT) + outline.setext_named(LICENSE_TEXT.removeprefix("## ")))
        block = section.replace("\n", eol)
        if licence:  # before the first License heading, ATX or setext, that is not inside fenced code
            updated = "".join(lines[: licence[0]]) + block + "".join(lines[licence[0] :])
        elif not text:
            updated = tail.replace("\n", eol)
        elif last_eol(text):  # one blank line before it, in the file's own last line ending, which removal takes back
            updated = text + last_eol(text) + tail.replace("\n", eol)
        else:  # no final newline: the section keeps that, which tells removal to take back both line endings
            updated = text + eol + eol + tail[:-1].replace("\n", eol)
        write(path, updated)
        print("  → README.md gains the Engineering loop section")
    elif not loop and heading:
        first = heading[0]
        after = next((i for i in outline.starts() if i > first), len(lines))  # the next heading, ATX or setext
        found = "".join(lines[first:after])
        before, rest = "".join(lines[:first]), "".join(lines[after:])
        if rest and same(found, section):
            write(path, before + rest)
        elif not rest and (same(found, section) or same(found, tail)):
            # the section ends the file: take back the one blank line the append put before it, when it is there
            mark = last_eol(before)
            write(path, before[: -len(mark)] if mark and before[: -len(mark)].endswith(mark) else before)
        elif not rest and same(found, tail[:-1]):  # appended to a file with no final newline: back to none
            mark = last_eol(before)
            body = before[: -len(mark)] if mark else before
            write(path, body[: -len(last_eol(body))] if last_eol(body) else body)
        else:
            print("  → README.md's Engineering loop section is the project's own wording: left as it is; remove it by hand")
            return
        print("  → README.md drops the Engineering loop section")
    elif not loop and title:
        print("  → README.md's Engineering loop section is the project's own wording: left as it is; remove it by hand")


def sync_loop_md(path: Path, opening: str) -> None:
    """Replace the old loop rule where it is loop.md's opening paragraph, the lines right after its title; a copy of
    it anywhere else (a quote in fenced code, a later section) is the project's text."""
    if not path.is_file():
        return
    text, _ = read(path)
    lines = text.splitlines(keepends=True)
    outline = Outline(lines)
    start = outline.atx[0] + 1 if outline.atx else 0
    first = next((i for i in range(start, len(lines)) if bare(lines[i]).strip()), None)
    if first is None:
        return
    for key in OLD_KEYS:
        old = OLD_RULE.format(key=key).splitlines()
        if [bare(entry) for entry in lines[first : first + len(old)]] == old:
            last = lines[first + len(old) - 1]
            replaced = bare(opening) + (last[len(bare(last)) :] or "")
            write(path, "".join(lines[:first]) + replaced + "".join(lines[first + len(old) :]))
            print("  → docs/agents/loop.md drops the loop rule, which AGENTS.md now holds")
            return
    if bare(lines[first]).startswith(OLD_START):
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
