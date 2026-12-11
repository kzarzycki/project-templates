"""copier update converts a project's docs/agents/ files to the YAML layout the pack reads (#252).

Each test starts from a real released tag of this template, writes the project's own content into the old files, updates
to the tree under test and reads the result with the real pack at its floor (PACK_REF): its gatekeeper loader and its
loop_config.py. The conversion is _yaml_layout.py's, a temporary migration (#253).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_agent_layer_generation import (
    MISE,
    ROOT,
    commit_project,
    isolated_agent_env,
    pinned_pack,
    run_mise_task,
    template_from_tag,
)

# The latest stable release and the latest dev release of this template, both still in the old layout.
STABLE, DEV = "v0.20.0", "v0.20.0-dev.2"
# The tag the tree under test is given: above both, so copier runs its migrations.
NEW = "v0.21.0"
FLOOR = "engineering-v0.37.45-dev"
OLD_PIN = "engineering-v0.37.19-dev"

# What the pack's gatekeeper reads from a .gatekeeper.yml (its own loader, strict), as JSON.
PROBE = """
import json, sys
sys.path.insert(0, sys.argv[1])
import gatekeeper as g
text = open(sys.argv[2]).read()
settings = g.settings(g.Policy(text), strict=True)
print(json.dumps({"settings": settings, "tracker": g.tracker_settings(text)}, default=str))
"""


def policy_read(project: Path) -> tuple[dict, list[str]]:
    """The settings and tracker the floor pack's gatekeeper reads from the project's .gatekeeper.yml, and its stderr."""
    scripts = pinned_pack() / "gatekeeper/skills/gatekeeper/scripts"
    probe = Path(tempfile.mkdtemp(prefix="policy-probe-")) / "probe.py"
    probe.write_text(PROBE)
    done = subprocess.run(
        ["uv", "run", "-q", "--with", "PyYAML==6.0.3", "python", str(probe), str(scripts), str(project / ".gatekeeper.yml")],
        capture_output=True, text=True,
    )
    shutil.rmtree(probe.parent, True)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout), done.stderr.splitlines()


def loop_config(project: Path, *words: str) -> subprocess.CompletedProcess[str]:
    """The floor pack's loop_config.py on the project, with no setup file of the host's own."""
    script = pinned_pack() / "omnigent/skills/omnigent-agents/scripts/loop_config.py"
    home = Path(tempfile.mkdtemp(prefix="loop-config-home-"))
    try:
        return subprocess.run(
            ["uv", "run", "-q", "--script", str(script), *words, "--repo", str(project)],
            capture_output=True, text=True, env={**os.environ, "HOME": str(home)},
        )
    finally:
        shutil.rmtree(home, True)


def replace(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text, (path, old)
    path.write_text(text.replace(old, new, 1))


def replace_block(path: Path, heading: str, body: str) -> None:
    """The ```yaml block under `## <heading>` replaced with `body`."""
    text = path.read_text()
    found = re.search(rf"(^## {heading}\n.*?^```yaml\n)(.*?)(^```)", text, re.DOTALL | re.MULTILINE)
    assert found, (path, heading)
    path.write_text(text[: found.start(2)] + body + text[found.end(2) :])


# The project's own policy: a non-default value for every setting the conversion moves. `{gate}` is the gate as a
# command (`loop.gate`) or as steps (`loop.gate_steps`).
POLICY = """spec:
  auto:
    - bug
loop:
  cap: 4
  ci: false
{gate}  machine_exit: 78
  required_checks:
    - ci-tests
issue_lint:
  mode: enforce
risk:
  verifier: true
  paths:
    - .github/**
    - docs/agents/gatekeeper.md
    - docs/agents/loop.md
    - src/billing/**
levels:
  low:
    merge: owner
  high:
    merge: owner
land:
  where: cloud
select:
  unkeyed: []
"""
GATES = {
    "gate": "  gate: GATE_TIER=full mise run check:all\n",
    "steps": (
        "  gate_steps:\n    - name: unit\n      command: mise run check:unit\n      where: any\n"
        "    - name: lint\n      command: mise run check:lint\n      where: any\n"
    ),
}
# The setting lines the old pack read in loop.md, each non-default.
LINES = """
Test report: .qualify/junit.xml
Gate base: LOOP_BASE
Gate cost: 4 cores, 8 GB, reserve 2 GB
Wall-clock variable: SELECT_SECONDS
Acceptance tests: mise run acceptance --
Acceptance budget: 15, 120
Cloud worker: claude-cloud, gate mise run check, env project-env
Placement: CI
Orchestration backend: omnigent
Lead autocompact: 200k
Worker tools: full
Verifier tools: playwright, github
Verifier session: fresh
"""
TRACKER = """components:
  area:api: the HTTP API under `src/api/`
  area:tooling: mise tasks and CI
categories:
  kind:ops: runbooks and alerts.
labels:
  customer-reported: filed from a support ticket.
renames:
  frontend: area:web
board:
  Intent: Inbox
  Needs owner: Inbox
  Ready: Ready
  Build: Doing
  Verify: Review
  Sign-off: Review
  Done: Done
"""
SETUP_EDIT = "# the project's own setup step\nmise run setup:db\n"


def status(project: Path) -> str:
    return subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"], cwd=project, capture_output=True, text=True
    ).stdout


class YamlLayoutMigrationTest(unittest.TestCase):
    def scratch(self) -> Path:
        path = Path(tempfile.mkdtemp(prefix="yaml-layout-"))
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def generate(self, template: Path, release: str, project: Path) -> None:
        subprocess.run(
            ["copier", "copy", "--trust", "--defaults", "--skip-tasks", "--vcs-ref", release, "--data",
             "project_name=yaml-layout", "--data", "project_type=software/python", str(template), str(project)],
            check=True, capture_output=True, text=True,
        )

    def project(self, release: str, gate: str = "gate") -> Path:
        """A project generated from `release` whose old files hold the project's own content, committed, beside a
        template repo whose `NEW` tag is the tree under test."""
        scratch = self.scratch()
        template = template_from_tag(scratch / "template", release, NEW)
        project = scratch / "project"
        self.generate(template, release, project)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        agents = project / "docs/agents"
        replace_block(agents / "gatekeeper.md", "Policy", POLICY.format(gate=GATES[gate]))
        replace(agents / "gatekeeper.md", "## Policy\n", "Policy changes go through the platform team.\n\n## Policy\n")
        loop = agents / "loop.md"
        replace(loop, "Who owns this repository and answers the loop's questions (a GitHub handle).", "@billing-owner")
        replace(
            loop,
            "Who and what uses this project, and so how a finding is judged: by what a user\nor the pipeline hits in use, "
            "or also by what a hostile input could do.",
            "The billing service's batch jobs, every night.",
        )
        replace(loop, "Affected tests: mise run test:affected\n", "Affected tests: mise run test:affected -- -x\n" + LINES)
        tracker = agents / "issue-tracker.md"
        replace_block(tracker, "Settings", TRACKER)
        replace(
            tracker,
            "customer data, credentials or private figures, and what to write instead.\n\"None\" is an answer.",
            "Customer names and invoice amounts: write the ticket id instead.",
        )
        replace(
            agents / "coding-standards.md",
            "time or identifiers are represented, or which inputs are trusted.\n",
            "time or identifiers are represented, or which inputs are trusted.\n\n- Money is integer cents, never a float.\n",
        )
        (agents / "runbook.md").write_text("# Runbook\n\nThe project's own file.\n")
        replace(project / ".claude/claude-cloud-setup.sh", "exit 0\n", SETUP_EDIT + "exit 0\n")
        replace(
            project / "apm.yml",
            "    - kzarzycki/agent-skills/engineering\n",
            f"    - git: kzarzycki/agent-skills/engineering\n      ref: {OLD_PIN}\n",
        )
        # the lock agent:sync wrote at the old pin (its deployed files left out: nothing here reads them)
        (project / "apm.lock.yaml").write_text(
            "lockfile_version: '4'\ndependencies:\n- repo_url: kzarzycki/agent-skills\n  name: engineering\n"
            f"  resolved_ref: {OLD_PIN}\n  virtual_path: engineering\n  deployed_files: []\n"
        )
        commit_project(project, "the project's own content")
        return project

    def update(self, project: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["copier", "update", "--trust", "--defaults", "--skip-tasks", "--vcs-ref", NEW],
            cwd=project, capture_output=True, text=True,
        )

    def assert_converted(self, project: Path, gate: str) -> None:
        for name in ("gatekeeper.md", "loop.md", "issue-tracker.md", "coding-standards.md"):
            self.assertFalse((project / "docs/agents" / name).exists(), name)
        self.assertEqual("# Runbook\n\nThe project's own file.\n", (project / "docs/agents/runbook.md").read_text())
        self.assertEqual([], sorted(str(p.relative_to(project)) for p in project.rglob("*.rej")))

        # The pack at the floor reads the same values, with no ignored: or deprecated: line.
        read, stderr = policy_read(project)
        self.assertEqual([], [line for line in stderr if line.startswith(("ignored:", "deprecated:"))], stderr)
        settings = read["settings"]
        if gate == "gate":
            self.assertEqual("GATE_TIER=full mise run check:all", settings["gate"])
        else:
            self.assertEqual(["unit", "lint"], [step["name"] for step in settings["gate_steps"]])
            self.assertEqual("mise run check:lint", settings["gate_steps"][1]["command"])
        self.assertEqual(78, settings["machine_exit"])
        self.assertEqual(["ci-tests"], settings["required_checks"])
        self.assertEqual("mise run test:affected -- -x", settings["affected_tests"])
        self.assertEqual(".qualify/junit.xml", settings["test_report"])
        self.assertEqual("LOOP_BASE", settings["gate_base"])
        self.assertEqual({"cores": "4", "gb": "8", "reserve_gb": "2"}, settings["gate_cost"])
        self.assertEqual("SELECT_SECONDS", settings["wall_clock_variable"])
        self.assertEqual("mise run acceptance --", settings["acceptance.tests"])
        self.assertEqual([15.0, 120.0], settings["acceptance.budget"])
        self.assertEqual(4, settings["cap"])
        self.assertEqual("approval", settings["levels"]["low"]["merge"])
        self.assertEqual("approval", settings["levels"]["high"]["merge"])
        self.assertEqual(["env:loop-work"], settings["land"]["needs"])
        self.assertEqual({"mode": "enforce"}, settings["issue_lint"])
        self.assertEqual(["bug"], settings["spec"]["auto"])
        # each moved file's new path joins the risk rule, so it still holds what it held
        self.assertEqual(
            [".github/**", ".gatekeeper.yml", ".agents/loop.md", ".agents/loop.yml", "src/billing/**"],
            settings["risk"]["paths"],
        )
        tracker = read["tracker"]
        self.assertEqual(["area:api", "area:tooling"], list(tracker["components"]))
        self.assertEqual({"kind:ops": "runbooks and alerts."}, tracker["categories"])
        self.assertEqual({"customer-reported": "filed from a support ticket."}, tracker["labels"])
        self.assertEqual({"frontend": "area:web"}, tracker["renames"])
        self.assertEqual("Doing", tracker["board"]["Build"])

        # A section the project left as the template had it keeps the new seed's text, its comments included.
        policy_text = (project / ".gatekeeper.yml").read_text()
        self.assertIn(
            "select:\n  # Checks whose pass is never reused, because they read what no record key covers (a live service,\n",
            policy_text,
        )

        # .agents/loop.yml holds the operational values, and the pack's strict check passes both files.
        checked = loop_config(project, "check")
        self.assertEqual(0, checked.returncode, checked.stdout + checked.stderr)
        shown = loop_config(project, "show")
        self.assertEqual(0, shown.returncode, shown.stderr)
        values = dict(line.split("  # ")[0].split(": ", 1) for line in shown.stdout.splitlines() if ": " in line)
        self.assertEqual({
            "agents.lead.autocompact": "200k",
            "agents.verifier.session": "fresh",
            "agents.verifier.tools": "playwright, github",
            "agents.worker.tools": "full",
            "backend": "omnigent",
            "cloud.env": "project-env",
            "cloud.gate": "mise run check",
            "cloud.worker": "claude-cloud",
            "placement": "CI",
        }, values)

        # All prose, the domain facts and the setup script's edit are kept.
        prose = (project / ".agents/loop.md").read_text()
        for text in ("@billing-owner", "The billing service's batch jobs, every night.",
                     "Customer names and invoice amounts: write the ticket id instead.",
                     "Policy changes go through the platform team."):
            self.assertIn(text, prose)
        self.assertNotRegex(prose, r"(?m)^(Affected tests|Gate cost|Cloud worker|Placement):")
        self.assertIn("- Money is integer cents, never a float.", (project / "docs/coding-standards.md").read_text())
        setup = project / ".agents/scripts/cloud-setup.sh"
        self.assertIn(SETUP_EDIT, setup.read_text())
        self.assertTrue(setup.stat().st_mode & 0o100)
        self.assertFalse((project / ".claude/claude-cloud-setup.sh").exists())

        # The pin is raised to the floor.
        self.assertIn(f"      ref: {FLOOR}\n", (project / "apm.yml").read_text())

    def check_release(self, release: str, gate: str) -> None:
        project = self.project(release, gate)
        updated = self.update(project)
        output = updated.stdout + updated.stderr
        self.assertEqual(0, updated.returncode, output)
        self.assertIn("`loop.ci` is gone from the pack", output)  # a dropped key is named
        self.assertIn(f"is below {FLOOR}", output)
        self.assertIn("read the converted .gatekeeper.yml before merging", output)
        self.assert_converted(project, gate)

        commit_project(project, "update")
        again = self.update(project)
        self.assertEqual(0, again.returncode, again.stdout + again.stderr)
        self.assertEqual("", status(project))

    def test_an_update_from_the_latest_stable_release_converts_every_setting_and_keeps_the_prose(self) -> None:
        self.check_release(STABLE, "gate")

    def test_an_update_from_the_latest_dev_release_converts_every_setting_and_keeps_the_prose(self) -> None:
        self.check_release(DEV, "steps")

    def test_a_project_that_kept_the_seeds_gets_the_new_seeds(self) -> None:
        scratch = self.scratch()
        template = template_from_tag(scratch / "template", STABLE, NEW)
        project, fresh = scratch / "project", scratch / "fresh"
        self.generate(template, STABLE, project)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        commit_project(project, "generate")
        updated = self.update(project)
        self.assertEqual(0, updated.returncode, updated.stdout + updated.stderr)
        self.generate(template, NEW, fresh)
        for name in (".gatekeeper.yml", ".agents/loop.yml", ".agents/loop.md", "docs/coding-standards.md",
                     ".agents/scripts/cloud-setup.sh"):
            self.assertEqual((fresh / name).read_text(), (project / name).read_text(), name)
        self.assertFalse((project / "docs/agents").exists())
        self.assertIn("Where `.gatekeeper.yml` keeps `loop.required` on", (project / "README.md").read_text())

    def assert_stopped(self, project: Path, reason: str) -> None:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project, capture_output=True, text=True).stdout
        updated = self.update(project)
        output = updated.stdout + updated.stderr
        self.assertNotEqual(0, updated.returncode, output)
        self.assertIn(reason, output)
        self.assertIn("Nothing was changed.", output)
        self.assertEqual("", status(project))
        self.assertEqual(head, subprocess.run(["git", "rev-parse", "HEAD"], cwd=project, capture_output=True, text=True).stdout)

    def test_a_value_that_cant_be_converted_stops_the_update_with_nothing_changed(self) -> None:
        for name, (old, new), reason in (
            ("gate cost", ("Gate cost: 4 cores, 8 GB, reserve 2 GB", "Gate cost: a lot"),
             "is not `Gate cost: <cores> cores, <GB> GB`"),
            ("hosts", ("Placement: CI", "Placement: hosts: mac-1, mac-2"), "names hosts, which the pack no longer reads"),
            ("merge value", ("  low:\n    merge: owner", "  low:\n    merge: sometimes"),
             "`levels.low.merge: sometimes` is none of gates, go, approval"),
            ("unknown key", ("  cap: 4\n", "  cap: 4\n  gate_retries: 2\n"), "`loop.gate_retries` no pack release reads"),
            ("cloud worker clause", ("Cloud worker: claude-cloud, gate mise run check, env project-env",
                                     "Cloud worker: claude-cloud, gate mise run check, region eu"),
             "is not `Cloud worker: <agent>[, gate <task>][, env <environment>]`"),
        ):
            with self.subTest(name):
                project = self.project(STABLE)
                for path in ("docs/agents/loop.md", "docs/agents/gatekeeper.md"):
                    text = (project / path).read_text()
                    if old in text:
                        (project / path).write_text(text.replace(old, new, 1))
                        break
                else:
                    self.fail(old)
                commit_project(project, "unconvertible")
                self.assert_stopped(project, reason)

    def test_an_old_file_and_its_destination_both_holding_the_projects_content_stop_the_update(self) -> None:
        for destination, text, reason in (
            (".gatekeeper.yml", "spec:\n  auto: true\n", ".gatekeeper.yml and the policy in docs/agents both hold"),
            ("docs/coding-standards.md", "# Coding standards\n\n- Times are UTC.\n",
             "docs/coding-standards.md and docs/agents/coding-standards.md both hold"),
            (".agents/loop.md", "# Loop facts\n\n## Owner\n\n@someone-else\n", ".agents/loop.md and docs/agents's prose both hold"),
            # the project's own new setup script beside its edited old one (the fixture edits .claude/'s)
            (".agents/scripts/cloud-setup.sh", "#!/bin/bash\n# the project's own\n",
             ".agents/scripts/cloud-setup.sh and .claude/claude-cloud-setup.sh both hold"),
        ):
            with self.subTest(destination):
                project = self.project(STABLE)
                (project / destination).parent.mkdir(parents=True, exist_ok=True)
                (project / destination).write_text(text)
                commit_project(project, "a destination of its own")
                self.assert_stopped(project, reason)

    def test_an_updated_project_fails_a_required_check_until_it_re_vendors(self) -> None:
        project = self.project(STABLE)
        updated = self.update(project)
        self.assertEqual(0, updated.returncode, updated.stdout + updated.stderr)
        commit_project(project, "update")
        env = isolated_agent_env(project)
        # a lint: task, so CI's required lint job (mise run check:lint) and the local-ci gate run it
        tasks = subprocess.run([MISE, "tasks", "ls", "--no-header"], cwd=project, env=env, capture_output=True, text=True)
        self.assertRegex(tasks.stdout, r"(?m)^lint:pack-lock ")
        lint = run_mise_task(project, env, "lint:pack-lock")
        self.assertEqual(1, lint.returncode, lint.stdout + lint.stderr)
        self.assertIn(f"apm.yml pins kzarzycki/agent-skills/engineering {FLOOR} (apm.lock.yaml: {OLD_PIN})", lint.stderr)
        self.assertIn("run mise run agent:sync", lint.stderr)
        # re-vendored, the lock holds the pin and it passes
        lock = project / "apm.lock.yaml"
        lock.write_text(lock.read_text().replace(OLD_PIN, FLOOR))
        passed = run_mise_task(project, env, "lint:pack-lock")
        self.assertEqual(0, passed.returncode, passed.stdout + passed.stderr)

    def test_an_update_raises_a_range_pin_and_its_sibling_packs_to_the_floor(self) -> None:
        # kzarzycki/blueprints#7 (a range pin locked below the floor) and kzarzycki/homelab#441 (a sibling pack left
        # behind, which apm refuses beside the raised engineering pin), through the migration copier.yml runs.
        project = self.project(STABLE)
        replace(
            project / "apm.yml",
            f"    - git: kzarzycki/agent-skills/engineering\n      ref: {OLD_PIN}\n",
            "    - git: kzarzycki/agent-skills/engineering\n      ref: ^0.7.0\n"
            "    - git: kzarzycki/agent-skills/gatekeeper\n      ref: gatekeeper-v0.1.30-next\n",
        )
        (project / "apm.lock.yaml").write_text(
            "lockfile_version: '4'\ndependencies:\n"
            + "".join(f"- repo_url: kzarzycki/agent-skills\n  name: {package}\n  resolved_ref: {ref}\n"
                      f"  virtual_path: {package}\n  deployed_files: []\n"
                      for package, ref in (("engineering", "engineering-v0.7.0"), ("gatekeeper", "gatekeeper-v0.1.30-next")))
        )
        commit_project(project, "a range pin and a sibling pack")

        updated = self.update(project)

        output = updated.stdout + updated.stderr
        self.assertEqual(0, updated.returncode, output)
        manifest = (project / "apm.yml").read_text()
        self.assertIn(f"    - git: kzarzycki/agent-skills/engineering\n      ref: {FLOOR}\n", manifest)
        self.assertIn("    - git: kzarzycki/agent-skills/gatekeeper\n      ref: gatekeeper-v0.37.45-dev\n", manifest)
        self.assertNotIn("^0.7.0", manifest)
        self.assertIn(f"kzarzycki/agent-skills/engineering pin ^0.7.0 (apm.lock.yaml: engineering-v0.7.0) is below {FLOOR}",
                      output)
        self.assertIn("kzarzycki/agent-skills/gatekeeper pin gatekeeper-v0.1.30-next is below", output)
        self.assertIn("raised to gatekeeper-v0.37.45-dev", output)

        commit_project(project, "update")
        env = isolated_agent_env(project)
        lint = run_mise_task(project, env, "lint:pack-lock")
        self.assertEqual(1, lint.returncode, lint.stdout + lint.stderr)
        self.assertIn(f"apm.yml pins kzarzycki/agent-skills/engineering {FLOOR} (apm.lock.yaml: engineering-v0.7.0)", lint.stderr)
        self.assertIn("apm.yml pins kzarzycki/agent-skills/gatekeeper gatekeeper-v0.37.45-dev "
                      "(apm.lock.yaml: gatekeeper-v0.1.30-next)", lint.stderr)
        # re-vendored, the lock holds both pins and it passes
        lock = project / "apm.lock.yaml"
        lock.write_text(lock.read_text().replace("engineering-v0.7.0", FLOOR)
                        .replace("gatekeeper-v0.1.30-next", "gatekeeper-v0.37.45-dev"))
        passed = run_mise_task(project, env, "lint:pack-lock")
        self.assertEqual(0, passed.returncode, passed.stdout + passed.stderr)

    def test_the_migration_is_temporary_and_names_its_removal(self) -> None:
        script = (ROOT / "_yaml_layout.py").read_text()
        self.assertRegex(script, r"ponytail:[^\n]*(\n[^\n]*)?https://github.com/kzarzycki/project-templates/issues/253")
        copier = (ROOT / "copier.yml").read_text()
        self.assertIn("_yaml_layout.py' convert", copier)
        self.assertIn("_yaml_layout.py' finish", copier)


def converter():
    """_yaml_layout.py as a module: its converters need only PyYAML (Jinja2 only renders the new seeds)."""
    spec = importlib.util.spec_from_file_location("_yaml_layout", ROOT / "_yaml_layout.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class YamlLayoutConvertersTest(unittest.TestCase):
    """The converters on one value each, where a full update would only repeat the fixture."""

    def setUp(self) -> None:
        self.layout = converter()

    def test_land_where_and_land_needs_keep_both_in_either_order(self) -> None:
        for land in ({"where": "cloud", "needs": ["tool:xcode"]}, {"needs": ["tool:xcode"], "where": "cloud"}):
            with self.subTest(order=list(land)):
                out = self.layout.policy({"land": land}, Path("gatekeeper.md"), [])
                self.assertEqual({"tool:xcode", "env:loop-work"}, set(out["land"]["needs"]))
                self.assertNotIn("where", out["land"])
        self.assertEqual({"needs": ["tool:xcode"]}, self.layout.policy({"land": {"where": "both", "needs": ["tool:xcode"]}}, Path("g"), [])["land"])

    def test_an_unknown_checks_key_stops(self) -> None:
        with self.assertRaisesRegex(self.layout.Stop, "`checks.gates` no pack release reads"):
            self.layout.policy({"checks": {"gates": "mise run check"}}, Path("gatekeeper.md"), [])
        self.assertEqual({"checks": {"gate": "mise run check"}}, self.layout.policy({"checks": {"gate": "mise run check"}}, Path("g"), []))

    def test_a_cloud_worker_line_it_cant_read_stops(self) -> None:
        for line in ("Cloud worker:", "Cloud worker: claude-cloud, region eu", "Cloud worker: claude-cloud, gate", "Cloud worker: , env x"):
            with self.subTest(line=line):
                with self.assertRaisesRegex(self.layout.Stop, "is not `Cloud worker: <agent>"):
                    self.layout.loop_lines(f"# Loop facts\n\n{line}\n", Path("loop.md"))
        values, _ = self.layout.loop_lines("Cloud worker: claude-cloud, env e, gate g\n", Path("loop.md"))
        self.assertEqual({"agent": "claude-cloud", "gate": "g", "env": "e"}, values["cloud_worker"])
        self.assertEqual("none", self.layout.loop_lines("Cloud worker: none (host workers)\n", Path("loop.md"))[0]["cloud_worker"])


if __name__ == "__main__":
    unittest.main()
