#!/usr/bin/env python3
"""Promote the newest dev tag to a stable tag, once its render checks are green.

Usage:
  promote.py pick                          print `dev=<tag>` and `stable=<tag>` when the newest dev tag is newer
                                           than the newest stable tag, else nothing
  promote.py tag DEV RESULT [--dry-run]    tag DEV's commit with its stable name when RESULT is "success";
                                           any other result tags nothing and exits 1 saying why

DEV is the tag `pick` named and the render checks ran on, so a dev tag made meanwhile is never promoted unchecked.
v0.15.0-dev.3 becomes v0.15.0, as agent-skills' release promotes its next tag. --dry-run prints the tag it would
create. The tag is made through the API (GH_REPO names the repository), the way release-next.yml makes a dev tag.
Needs git, the standard library and, to create a tag, gh.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from next_tag import DEV, STABLE, git  # noqa: E402


def newest_dev(tags: list[str]) -> str | None:
    devs = {tuple(map(int, m.groups())): t for t in tags if (m := DEV.match(t))}
    return devs[max(devs)] if devs else None


def stable_of(dev: str, tags: list[str]) -> str | None:
    """The stable tag DEV becomes, or None when a stable tag at or above it exists."""
    major, minor, patch, _ = map(int, DEV.match(dev).groups())
    newest = max((tuple(map(int, m.groups())) for t in tags if (m := STABLE.match(t))), default=(0, 0, 0))
    return f"v{major}.{minor}.{patch}" if (major, minor, patch) > newest else None


def main(argv: list[str]) -> int:
    tags = git("tag", "--list")
    if argv == ["pick"]:
        dev = newest_dev(tags)
        stable = dev and stable_of(dev, tags)
        if stable:
            print(f"dev={dev}\nstable={stable}")
        else:
            print(f"nothing to promote: the newest dev tag is {dev or 'absent'}, the newest stable is not older", file=sys.stderr)
        return 0
    if argv[:1] == ["tag"] and len(argv) >= 3 and argv[3:] in ([], ["--dry-run"]):  # any other 4th word is usage, never a live tag
        dev, result, dry_run = argv[1], argv[2], argv[3:] == ["--dry-run"]
        if not DEV.match(dev) or dev not in tags:
            raise SystemExit(f"{dev} is not a dev tag of this repository")
        stable = stable_of(dev, tags)
        if not stable:
            print(f"nothing to promote: a stable tag at or above {dev} exists")
            return 0
        if result != "success":
            print(f"not promoting {dev} to {stable}: its render checks ended {result}, so no stable tag is made")
            return 1
        sha = git("rev-parse", f"{dev}^{{commit}}")[0]
        if dry_run:
            print(f"dry run: would tag {sha} as {stable} (from {dev})")
            return 0
        subprocess.run(["gh", "api", "-X", "POST", f"repos/{os.environ['GH_REPO']}/git/refs",
                        "-f", f"ref=refs/tags/{stable}", "-f", f"sha={sha}", "--jq", ".ref"], check=True)
        print(f"tagged {sha} as {stable} (from {dev})")
        return 0
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
