#!/usr/bin/env python3
"""Copier migration, after every update's merge (copier.yml): README.md and docs/agents/loop.md follow the loop (#227).

Both files are seeds (`_skip_if_exists`), so an update never merges a template change into them. This script makes
the two changes the loop line's move needs, and only where the file still holds the template's own text:

- README.md: with the loop on, add the `## Engineering loop` section when the file has no such heading, before
  `## License` (else at the end). With the loop off, remove the section when it is there exactly as the template
  renders it. Any other text is the project's and stays.
- docs/agents/loop.md: an earlier release opened it with the loop rule ("Every change that lands as a PR runs the
  `engineering-loop` skill, unless ..."), which now lives in AGENTS.md. Where that paragraph is there exactly as a
  release rendered it (`opt_out: true` or `required: false`), it gives way to the seed's current opening sentence.
  An edited paragraph stays, and the script says so.

The texts come from the template itself: the section from templates/_loop/_readme_section.md.jinja, the sentence
from templates/_loop/agents/loop.md.jinja. Idempotent. Run from the project root.

Usage: _loop_docs.py <template root> <loop answer: true|false>
"""

from __future__ import annotations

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


def readme_section(template: Path) -> str:
    """The section as the template renders it with the loop on: the partial without its `{% if loop %}` guard."""
    text = (template / "templates/_loop/_readme_section.md.jinja").read_text()
    guard, end = "{% if loop %}", "{% endif %}"
    assert text.startswith(guard) and text.endswith(end), "the partial's guard changed; update _loop_docs.py"
    return text[len(guard) : -len(end)]


def loop_opening(template: Path) -> str:
    """The seed's current opening sentence, the line that replaces the old rule."""
    for line in (template / "templates/_loop/agents/loop.md.jinja").read_text().splitlines(keepends=True):
        if line.startswith(NEW_START):
            return line
    raise SystemExit("_loop_docs.py: loop.md.jinja has no opening sentence to read")


def sync_readme(path: Path, section: str, loop: bool) -> None:
    if not path.is_file():
        return
    text = path.read_text()
    if loop and HEADING not in text:
        at = text.rfind("\n" + LICENSE)
        if text.startswith(LICENSE):
            at = 0
        elif at >= 0:
            at += 1
        updated = text[:at] + section + text[at:] if at >= 0 else text.rstrip("\n") + "\n\n" + section.rstrip("\n") + "\n"
        path.write_text(updated)
        print("  → README.md gains the Engineering loop section")
    elif not loop and section in text:
        path.write_text(text.replace(section, "", 1))
        print("  → README.md drops the Engineering loop section")
    elif not loop and HEADING in text:
        print("  → README.md's Engineering loop section is the project's own wording: left as it is; remove it by hand")


def sync_loop_md(path: Path, opening: str) -> None:
    if not path.is_file():
        return
    text = path.read_text()
    for key in OLD_KEYS:
        old = OLD_RULE.format(key=key)
        if old in text:
            path.write_text(text.replace(old, opening, 1))
            print("  → docs/agents/loop.md drops the loop rule, which AGENTS.md now holds")
            return
    if OLD_START in text:
        print("  → docs/agents/loop.md's loop rule is the project's own wording: left as it is. AGENTS.md now holds "
              "the loop line; remove the rule from loop.md by hand")


def main() -> None:
    template, answer = Path(sys.argv[1]), sys.argv[2].strip().lower()
    if answer not in ("true", "false"):
        raise SystemExit(f"_loop_docs.py: the loop answer is true or false, not {sys.argv[2]!r}")
    sync_readme(Path("README.md"), readme_section(template), answer == "true")
    sync_loop_md(Path("docs/agents/loop.md"), loop_opening(template))


if __name__ == "__main__":
    main()
