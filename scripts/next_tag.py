#!/usr/bin/env python3
"""Print the dev tag the given commit (default HEAD) should get, or nothing when it is already tagged.

Usage: next_tag.py [SHA]

The tag is v<major>.<minor+1>.0-dev.<N> over the newest stable tag: copier reads tags as PEP 440, so
`-next` would not parse, and a dev tag sorts below its stable release, which keeps copier's migration
versions (0.14.x) in range. N counts up per base. Needs only git and the standard library.
"""
from __future__ import annotations

import re
import subprocess
import sys

STABLE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
DEV = re.compile(r"^v(\d+)\.(\d+)\.(\d+)-dev\.(\d+)$")


def next_tag(tags: list[str], at_commit: list[str]) -> str | None:
    if any(STABLE.match(t) or DEV.match(t) for t in at_commit):
        return None  # a release or an earlier run already named this commit
    stable = [tuple(map(int, m.groups())) for t in tags if (m := STABLE.match(t))]
    if not stable:
        raise SystemExit("no stable vX.Y.Z tag to count from")
    major, minor, _ = max(stable)
    base = f"v{major}.{minor + 1}.0"
    taken = [int(m.group(4)) for t in tags if (m := DEV.match(t)) and t.startswith(f"{base}-dev.")]
    return f"{base}-dev.{max(taken, default=0) + 1}"


def git(*args: str) -> list[str]:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.split()


if __name__ == "__main__":
    sha = sys.argv[1] if len(sys.argv) > 1 else "HEAD"
    print(next_tag(git("tag", "--list"), git("tag", "--points-at", sha)) or "")
