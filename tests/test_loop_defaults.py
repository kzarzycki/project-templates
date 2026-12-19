"""The loop's defaults every project renders (#344): risk levels, a verifier on each bump lane, dependency tiers,
spike and project branches, and no message telling a contributor to commit installed skills."""

from __future__ import annotations

import json
import re
import subprocess
import unittest
from pathlib import Path

import yaml

from tests.test_agent_layer_generation import ROOT, render
from tests.test_yaml_layout import PROBE
from tests.test_agent_layer_generation import gatekeeper_scripts


def rendered(project_type: str = "software/python", **answers: object) -> Path:
    return render(project_type, loop=True, **answers)


def policy(project: Path) -> dict:
    return yaml.safe_load((project / ".gatekeeper.yml").read_text())


class LoopDefaultsTest(unittest.TestCase):
    def test_loop_defaults_risk(self) -> None:
        for project_type in ("software/python", "software/node", "authoring/content"):
            with self.subTest(project_type):
                rules = policy(rendered(project_type))
                self.assertEqual({"spec": "approval", "merge": "gates"}, rules["levels"]["high"])
                self.assertEqual([".github/**", ".gatekeeper.yml", ".agents/loop.*"], rules["risk"]["critical_paths"])
                listed = rules["risk"].get("paths", []) + rules["risk"]["critical_paths"]
                self.assertFalse([path for path in listed if path.startswith("apm.")], listed)
                self.assertEqual("required", rules["bot"]["pack-bump"]["verifier"])
                self.assertEqual("required", rules["bot"]["renovate"]["verifier"])

    def test_loop_defaults_branches(self) -> None:
        project = rendered()
        rules = policy(project)
        auto = rules["spec"]["auto"]
        self.assertEqual(["bug", "follow-up", "sub-issue"], auto[:3])
        paths = [item["paths"] for item in auto if isinstance(item, dict)][0]
        self.assertIn("docs/**", paths)
        self.assertIn("tests/**", paths)
        self.assertEqual({"required": True, "cap": 3}, rules["loop"])
        self.assertEqual({"project/*": {"loop": {"required": False, "spec_required": False}}}, rules["targets"])
        self.assertEqual({"loop": {"ignore_branches": ["spike/*", "project/*"]}}, yaml.safe_load((project / ".agents/loop.yml").read_text()))
        done = subprocess.run(
            ["uv", "run", "-q", "--with", "PyYAML==6.0.3", "python", "-c", PROBE, str(gatekeeper_scripts()), str(project / ".gatekeeper.yml")],
            capture_output=True, text=True,
        )
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertEqual({"required": True, "cap": 3}, json.loads(done.stdout)["loop"] | {})

    def test_own_skills_stay_tracked_through_gitignore_negations(self) -> None:
        text = (rendered(own_skills="['review', 'deploy']") / ".gitignore").read_text()
        self.assertIn("\n!/.claude/skills/review\n!/.claude/skills/deploy\n", text)
        # agent:sync fills the pack block between the markers the template renders, so the negations stay last and win
        project = rendered(own_skills="['review', 'deploy']")
        ignore = project / ".gitignore"
        ignore.write_text(ignore.read_text().replace("# <<< pack-declared", ".claude/skills/*\n# <<< pack-declared", 1))
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        for name in ("review", "deploy", "installed"):
            (project / ".claude/skills" / name).mkdir(parents=True)
            (project / ".claude/skills" / name / "SKILL.md").write_text("x")
        ignored = lambda name: subprocess.run(["git", "check-ignore", "-q", f".claude/skills/{name}/SKILL.md"], cwd=project).returncode == 0
        self.assertFalse(ignored("review") or ignored("deploy"))
        self.assertTrue(ignored("installed"))
        self.assertNotIn("!/.claude/skills", (rendered() / ".gitignore").read_text())

    def test_no_message_tells_a_contributor_to_commit_installed_skills(self) -> None:
        pattern = re.compile(r"commit (its|the) output|commit the installed", re.IGNORECASE)
        for path in [*(ROOT / "templates").rglob("*"), ROOT / "_pack_pin.sh"]:
            if path.is_file():
                self.assertIsNone(pattern.search(path.read_text(errors="ignore")), path)


class RenovateTiersTest(unittest.TestCase):
    def config(self, **answers: object) -> list[dict]:
        project = rendered(**answers)
        return json.loads((project / "renovate.json").read_text())["packageRules"]

    def test_renovate_tiers(self) -> None:
        rules = self.config()
        routine = [r for r in rules if r.get("description", "").startswith("Routine:") and "patch" in r.get("matchUpdateTypes", [])]
        self.assertTrue(routine)
        for rule in routine:
            self.assertIs(True, rule["automerge"], rule["description"])
            self.assertNotIn("major", rule["matchUpdateTypes"])
            self.assertNotIn("risk:critical", rule.get("addLabels", []))
        critical = [r for r in rules if "risk:critical" in r.get("addLabels", [])]
        for rule in critical:
            self.assertIs(False, rule["automerge"], rule["description"])
        by_kind = {kind: [r for r in critical if r["description"].startswith(f"{kind}") or kind in r["description"]] for kind in ("major", "0.x", "core runtime", "security-sensitive")}
        for kind, found in by_kind.items():
            self.assertTrue(found, kind)
        major = [r for r in critical if r.get("matchUpdateTypes") == ["major"]]
        self.assertEqual(1, len(major))
        zero = [r for r in critical if r.get("matchCurrentVersion")]
        self.assertEqual(["minor"], zero[0]["matchUpdateTypes"])
        self.assertTrue(re.match(zero[0]["matchCurrentVersion"].strip("/"), "0.4.1"))
        self.assertFalse(re.match(zero[0]["matchCurrentVersion"].strip("/"), "1.4.1"))
        runtime = [r for r in critical if "mise" in r.get("matchManagers", [])]
        self.assertIn("dockerfile", runtime[0]["matchManagers"])
        self.assertTrue(any({"python", "uv", "node"} <= set(r.get("matchPackageNames", [])) for r in critical))
        # Renovate lets a later rule override an earlier one, so every critical rule follows every routine automerge rule
        last_routine = max(rules.index(r) for r in routine)
        for rule in critical:
            self.assertGreater(rules.index(rule), last_routine, rule["description"])
        sensitive = [r for r in critical if r.get("groupName") == "security-sensitive"]
        self.assertEqual(1, len(sensitive))  # one named list, edited in one place
        self.assertIn("cryptography", sensitive[0]["matchPackageNames"])

    def test_renovate_tiers_hold_with_the_agent_layer_off(self) -> None:
        json.loads((rendered(include_agent_layer=False) / "renovate.json").read_text())


if __name__ == "__main__":
    unittest.main()
