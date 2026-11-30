"""#184: `copier update` keeps a repo's own PR template, whatever its case, as `copier copy` does (#176)."""

from __future__ import annotations

import subprocess
import unittest

from tests.test_agent_layer_generation import retag_template, template_repo
from tests.test_loop_switch import GIT, files, scratch

OWN = b"our own pull request template\n"


class PrTemplateUpdateTest(unittest.TestCase):
    def test_an_update_keeps_the_repos_own_pr_template_and_adds_none_beside_it(self) -> None:
        for own in (".github/pull_request_template.md", "docs/pull_request_template.md"):
            with self.subTest(own=own):
                self.update_keeps(own)

    def test_an_update_of_a_repo_with_no_pr_template_succeeds(self) -> None:
        template = template_repo(scratch(), "template", "v1.0.0")
        project = scratch() / "project"
        project.mkdir()
        (project / "x.txt").write_text("x\n")
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "seed"], cwd=project, check=True)
        retag_template(template, "v1.0.1", {"README.md": ("# ", "# New ")})
        for arguments in (
            ["copy", "--defaults", "--trust", "--vcs-ref", "v1.0.0", "--data", "project_name=own", "--data", "project_type=software/python",
             "--data", "loop=false", "--skip", ".github/PULL_REQUEST_TEMPLATE.md", str(template), "."],
            ["update", "--defaults", "--trust", "--vcs-ref", "v1.0.1"],
        ):
            result = subprocess.run(["copier", *arguments], cwd=project, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            subprocess.run(["git", "add", "-A"], cwd=project, check=True)
            if arguments[0] == "copy":  # the repo drops the PR template the copy wrote: no tracked PR template is left
                subprocess.run(["git", "rm", "-qf", "--ignore-unmatch", ".github/PULL_REQUEST_TEMPLATE.md"], cwd=project, check=True)
            subprocess.run([*GIT, "commit", "--no-verify", "-qm", arguments[0]], cwd=project, check=True)

    def update_keeps(self, own: str) -> None:
        # On a case-insensitive filesystem (macOS) the repo's file is the template's `PULL_REQUEST_TEMPLATE.md`, and
        # copier's update deleted it when the repo's copy differed from the render. On Linux the two are two files and
        # nothing is deleted, so there the test passes with or without the migration; it guards macOS and that no second PR template appears.
        template = template_repo(scratch(), "template", "v1.0.0")
        project = scratch() / "project"
        (project / own).parent.mkdir(parents=True)
        (project / own).write_bytes(OWN)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "seed"], cwd=project, check=True)
        # the template edits its own PR template too: on one file (macOS) copier overwrites the repo's text with it
        retag_template(template, "v1.0.1", {"README.md": ("# ", "# New "), "templates/_base/_pull_request_template.md": ("## Summary\n", "## Summary\n<!-- changed in v1.0.1 -->\n")})
        for arguments in (
            ["copy", "--defaults", "--trust", "--vcs-ref", "v1.0.0", "--data", "project_name=own", "--data", "project_type=software/python",
             "--data", "loop=false", "--skip", ".github/PULL_REQUEST_TEMPLATE.md", str(template), "."],
            ["update", "--defaults", "--trust", "--vcs-ref", "v1.0.1"],
        ):
            result = subprocess.run(["copier", *arguments], cwd=project, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            subprocess.run(["git", "add", "-A"], cwd=project, check=True)
            subprocess.run([*GIT, "commit", "--no-verify", "-qm", arguments[0]], cwd=project, check=True)
        after = files(project)
        self.assertEqual(OWN, after.get(own))
        self.assertEqual([own], sorted(n for n in after if n.lower().endswith("pull_request_template.md")))


if __name__ == "__main__":
    unittest.main()
