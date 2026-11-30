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
        retag_template(template, "v1.0.1", {"README.md": ("# ", "# New ")})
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
