"""Importing the tests fetches the release tags a clone lacks: a Claude cloud session can start from a shallow clone with none,
and tests render projects from old releases' tags. There zizmor also runs offline: the session's GitHub token is a
stand-in github.com refuses (401)."""
import os
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if os.environ.get("CLAUDE_CODE_REMOTE") == "true":
    os.environ["ZIZMOR_OFFLINE"] = "true"
if not subprocess.run(["git", "tag", "-l", "v0.14.2"], cwd=_ROOT, capture_output=True).stdout:
    subprocess.run(["git", "fetch", "-q", "--tags", "origin"], cwd=_ROOT)  # a failure shows in the test that needs a tag
