"""#184: `copier update` keeps a repo's own PR template, whatever its case, as `copier copy` does (#176)."""

from __future__ import annotations

import subprocess
import unittest

import yaml

from tests.test_agent_layer_generation import ROOT, retag_template, template_repo
from tests.test_loop_switch import GIT, files, scratch

OURS = ".github/PULL_REQUEST_TEMPLATE.md"
OWN = b"our own pull request template\n"
LINE = f'  - "{OURS}"\n'


class PrTemplateUpdateTest(unittest.TestCase):
    def test_the_template_never_rewrites_a_pr_template_the_repo_has(self) -> None:
        # works on any filesystem: copier's update diff treats `pull_request_template.md` and ours as one file on macOS
        self.assertIn(OURS, yaml.safe_load((ROOT / "copier.yml").read_text())["_skip_if_exists"])

    def test_an_update_from_a_version_that_shipped_the_template_keeps_the_repos_lowercase_one(self) -> None:
        # The copy skips ours, as the README says, so the update below is the first run that could remove it.
        # v1.0.0 stands for a release from before the entry existed. On a case-insensitive filesystem (macOS) the
        # update deleted the repo's file; on Linux the two names are two files and the repo's is never touched.
        template = template_repo(scratch(), "template", "v1.0.0", {"copier.yml": (LINE, "")})
        retag_template(template, "v1.0.1", {"copier.yml": ("  - \"docs/agents/*.md\"\n", "  - \"docs/agents/*.md\"\n" + LINE)})
        project = scratch() / "project"
        (project / ".github").mkdir(parents=True)
        (project / ".github/pull_request_template.md").write_bytes(OWN)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "--no-verify", "-qm", "seed"], cwd=project, check=True)
        for arguments in (
            ["copy", "--defaults", "--skip-tasks", "--trust", "--vcs-ref", "v1.0.0", "--skip", OURS, "--data", "project_name=own", "--data", "project_type=software/python", "--data", "loop=false", str(template), "."],
            ["update", "--defaults", "--skip-tasks", "--trust", "--vcs-ref", "v1.0.1"],
        ):
            result = subprocess.run(["copier", *arguments], cwd=project, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            subprocess.run(["git", "add", "-A"], cwd=project, check=True)
            subprocess.run([*GIT, "commit", "--no-verify", "-qm", arguments[0]], cwd=project, check=True)
        self.assertEqual(OWN, files(project).get(".github/pull_request_template.md"))
        self.assertIn("_commit: v1.0.1", (project / ".copier-answers.yml").read_text())


if __name__ == "__main__":
    unittest.main()
