"""#312: a real copier update keeps a project's own hosts and settings in .claude/claude-cloud-environment.json and
adds the template's hosts, with no conflict."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

from tests.test_adopt_merge import TASKS_ENV
from tests.test_agent_layer_generation import commit_project, generate_project, retag_template, template_repo
from tests.test_loop_switch import scratch

ENVIRONMENT = ".claude/claude-cloud-environment.json"
TEMPLATE = "templates/_base/_claude_cloud_environment.json"
OWN = {
    "network": {"access": "custom", "allowed_hosts": ["registry.example.org", "data.example.org", "mise.run"]},
    "variables": {"OUR_VARIABLE": "1"},
    "registries": [],
    "proof": ["mise run check:ours"],
}


def update(project: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["copier", "update", "--trust", "--defaults"], cwd=project, env=TASKS_ENV,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True)


class CloudEnvironmentMergeTest(unittest.TestCase):
    def project(self, own: dict | None) -> Path:
        template = template_repo(scratch(), "template", "v1.0.0")
        project = scratch() / "project"
        generate_project(template, project)
        if own is not None:
            (project / ENVIRONMENT).write_text(json.dumps(own, indent=2) + "\n")
            commit_project(project, "the project's own cloud environment")
        # the next release adds one host to the template's list
        retag_template(template, "v1.1.0", {TEMPLATE: ('"allowed_hosts": [', '"allowed_hosts": ["new-template-host.example.net", ')})
        return project

    def test_an_update_adds_the_template_hosts_and_keeps_the_projects_hosts_and_settings(self) -> None:
        project = self.project(OWN)
        result = update(project)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        text = (project / ENVIRONMENT).read_text()
        self.assertNotIn("<<<<<<<", text)
        merged = json.loads(text)
        hosts = merged["network"]["allowed_hosts"]
        self.assertEqual(["registry.example.org", "data.example.org", "mise.run"], hosts[:3])  # the project's, in its order
        self.assertIn("new-template-host.example.net", hosts)
        self.assertIn("productionresultssa0.blob.core.windows.net", hosts)
        self.assertEqual(len(hosts), len(set(hosts)))
        self.assertEqual("custom", merged["network"]["access"])
        # zizmor's online audits fail on a cloud session's stand-in token, so a project's own variables gain the switch
        self.assertEqual({"ZIZMOR_OFFLINE": "true", **OWN["variables"]}, merged["variables"])
        rest = lambda environment: {k: v for k, v in environment.items() if k not in ("network", "variables")}
        self.assertEqual(rest(OWN), rest(merged))
        self.assertIn("merged the template's allowed_hosts", result.stdout)

    def test_a_second_update_changes_nothing(self) -> None:
        project = self.project(OWN)
        self.assertEqual(0, update(project).returncode)
        first = (project / ENVIRONMENT).read_text()
        commit_project(project, "update")
        self.assertEqual(0, update(project).returncode)
        self.assertEqual(first, (project / ENVIRONMENT).read_text())

    def test_a_project_that_never_changed_the_file_gets_the_templates_new_host(self) -> None:
        project = self.project(None)
        result = update(project)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        merged = json.loads((project / ENVIRONMENT).read_text())
        self.assertEqual("default", merged["network"]["access"])
        self.assertEqual({"ZIZMOR_OFFLINE": "true"}, merged["variables"])
        self.assertIn("new-template-host.example.net", merged["network"]["allowed_hosts"])
        self.assertEqual(["mise run check"], merged["proof"])


if __name__ == "__main__":
    unittest.main()
