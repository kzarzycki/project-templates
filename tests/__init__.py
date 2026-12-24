"""Importing the tests fetches the release tags a clone lacks: a Claude cloud session can start from a shallow clone with none,
and tests render projects from old releases' tags. There it also drops the session's GitHub token, a stand-in github.com
refuses (401), so the tests' own zizmor runs go offline."""
import os
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if os.environ.get("CLAUDE_CODE_REMOTE") == "true":
    os.environ.pop("GH_TOKEN", None)
    os.environ.pop("GITHUB_TOKEN", None)
if not subprocess.run(["git", "tag", "-l", "v0.14.2"], cwd=_ROOT, capture_output=True).stdout:
    subprocess.run(["git", "fetch", "-q", "--tags", "origin"], cwd=_ROOT)  # a failure shows in the test that needs a tag
