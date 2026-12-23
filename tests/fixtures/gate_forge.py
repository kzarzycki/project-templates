#!/usr/bin/env python3
"""A fake `gh` for the gate rehearsal tests: a forge holding one open PR, read over REST, under a read-only token.

Every write is refused as GitHub refuses one (HTTP 403) and noted in $GATE_FORGE_WRITES. $GATE_FORGE_SPEC, when set,
makes the PR close issue #7 as that JSON describes it.
$GATE_FORGE_REFUSE names a path, or `path?page=N`, whose read is refused too. An unknown read fails, so a new gatekeeper call shows up.
"""
import json
import os
import re
import subprocess
import sys

PR, HEAD, BEFORE_TODAY = 5, "a" * 40, "2026-01-01T00:00:00Z"


def answer(path: str) -> object:
    spec = json.loads(os.environ.get("GATE_FORGE_SPEC") or "null")
    pull = {
        "number": PR, "title": "a sample change", "body": "Closes #7" if spec else "", "state": "open", "draft": False,
        "merged": False, "merged_at": None, "mergeable": True, "mergeable_state": "clean", "created_at": BEFORE_TODAY,
        "user": {"login": "someone", "type": "User"}, "labels": [], "node_id": "PR_1", "auto_merge": None,
        "head": {"ref": "topic", "sha": HEAD, "repo": {"full_name": "o/r"}},
        "base": {"ref": "main", "sha": "b" * 40, "repo": {"full_name": "o/r", "default_branch": "main"}},
    }
    if spec and path == "issues/7":
        return {"number": 7, "title": "a spec", "body": "## Problem\nx\n", "state": "open", "created_at": BEFORE_TODAY,
                "updated_at": BEFORE_TODAY, "labels": [{"name": name} for name in spec["labels"]], "node_id": "I_7",
                "user": {"login": "someone", "type": "User"}, "assignees": []}
    if spec and path == "issues/7/timeline":
        return [{"event": "labeled", "created_at": "2026-12-01T00:00:00Z", "label": {"name": "approved:spec"},
                 "actor": {"login": "someone", "type": "User"}}]
    if path.startswith("collaborators/"):
        return {"permission": "admin"}
    if path == "":
        return {"default_branch": "main", "full_name": "o/r", "private": False, "owner": {"login": "o", "type": "User"}}
    if path == f"pulls/{PR}":
        return pull
    if path == "pulls":  # the merged PRs a land reads
        return []
    if path == "branches/main":
        return {"name": "main", "protected": False, "protection": {}, "commit": {"sha": "b" * 40}}
    if path.endswith("/status"):
        return {"statuses": [], "state": "pending", "total_count": 0}
    lists = ("/timeline", "/reviews", "/files", "/comments", "/review_threads", "/commits", "/check-runs",
             "/check-suites", "/runs", "rules/branches/main", "/sub_issues")
    if path.endswith(lists):
        return []
    sys.exit("gh: Not Found (HTTP 404)")


def main(args: list[str]) -> None:
    assert args[:1] == ["api"], f"the fake forge only answers `gh api`: {args}"
    method = next((value for flag, value in zip(args, args[1:]) if flag in ("-X", "--method")), None)
    body = any(arg in ("-f", "-F", "--field", "--raw-field", "--input") for arg in args)
    if (method or ("POST" if body else "GET")).upper() != "GET" or "graphql" in args:
        with open(os.environ["GATE_FORGE_WRITES"], "a") as writes:
            writes.write(" ".join(args) + "\n")
        sys.exit("gh: Resource not accessible by integration (HTTP 403)")
    route = next(arg for arg in args[1:] if arg.startswith("repos/"))
    path, _, query = route.partition("?")
    path = re.sub(r"^repos/[^/]+/[^/]+/?", "", path)
    page = int((re.search(r"(?:^|&)page=(\d+)", query) or [0, 1])[1])
    if os.environ.get("GATE_FORGE_REFUSE") in (path, f"{path}?page={page}"):
        sys.exit("gh: Resource not accessible by integration (HTTP 403)")
    jq = args[args.index("--jq") + 1] if "--jq" in args else ""
    if path == "pulls" and "state=open" in query:  # gate-check.sh's own --jq, run by the real jq
        listed = os.environ.get("GATE_FORGE_OPEN", json.dumps([{"number": PR, "draft": False, "user": {"login": "someone"}}]))
        listed = json.dumps(json.loads(listed)[(page - 1) * 100:page * 100])  # GitHub's paging, 100 at a time
        subprocess.run(["jq", "-r", jq], input=listed, text=True, check=True)
        return
    found = answer(path)
    if jq:  # a paginated list's `.[]`; every other --jq here selects from nothing, which prints nothing
        for item in found if jq == ".[]" else []:
            print(json.dumps(item))
        return
    print(json.dumps(found))


if __name__ == "__main__":
    main(sys.argv[1:])
