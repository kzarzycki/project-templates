"""The loop's defaults every project renders (#344): risk levels, a verifier on each bump lane, dependency tiers,
spike and project branches, and no message telling a contributor to commit installed skills."""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from tests.test_agent_layer_generation import ROOT, gatekeeper_scripts, render
from tests import test_pack_declared_lines
from tests.test_yaml_layout import PROBE


def rendered(project_type: str = "software/python", **answers: object) -> Path:
    return render(project_type, loop=True, **answers)


def policy(project: Path) -> dict:
    return yaml.safe_load((project / ".gatekeeper.yml").read_text())


class LoopDefaultsTest(unittest.TestCase):
    def test_loop_defaults_risk(self) -> None:
        for project_type in ("software/python", "software/node", "authoring/content"):
            with self.subTest(project_type):
                rules = policy(rendered(project_type))
                levels = {row["name"]: row for row in rules["risk"]["levels"]}
                self.assertEqual(["low", "high", "critical"], list(levels))
                self.assertEqual(
                    ("approval", "gates"), (levels["high"]["spec"], levels["high"]["merge"])
                )
                self.assertEqual(
                    [".github/**", ".gatekeeper.yml", ".agents/loop.*"],
                    levels["critical"]["when"]["paths"],
                )
                listed = [
                    path
                    for row in rules["risk"]["levels"]
                    for path in row.get("when", {}).get("paths", [])
                ]
                self.assertFalse(
                    [path for path in listed if path.startswith("apm.")], listed
                )
                self.assertEqual("required", rules["bot_lanes"]["pack-bump"]["verifier"])
                self.assertEqual("tag-pin", rules["bot_lanes"]["renovate-pack-bump"]["verifier"])
                self.assertEqual("renovate/agent-packages", rules["bot_lanes"]["renovate-pack-bump"]["branch"])
                self.assertEqual(["evidence"], rules["bot_lanes"]["renovate-pack-bump"]["waive"])
                self.assertEqual("required", rules["bot_lanes"]["renovate"]["verifier"])

    def test_loop_defaults_branches(self) -> None:
        project = rendered()
        rules = policy(project)
        self.assertEqual({"auto": True}, rules["spec"])
        self.assertNotIn("loop", rules)  # the pass budget moved to .agents/loop.yml (#4832)
        self.assertEqual(
            {"project/*": {"land": {"require_trail": False}, "spec": {"required": False}}},
            rules["branches"],
        )
        self.assertEqual(
            {"workflow": {"max_passes": 3}},
            yaml.safe_load((project / ".agents/loop.yml").read_text()),
        )
        self.assertEqual(
            {"ignore_branches": ["spike/*", "project/*"]},
            yaml.safe_load((project / ".agents/guards.yml").read_text()),
        )
        done = subprocess.run(
            [
                "uv",
                "run",
                "-q",
                "--with",
                "PyYAML==6.0.3",
                "python",
                "-c",
                PROBE,
                str(gatekeeper_scripts()),
                str(project / ".gatekeeper.yml"),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        read = json.loads(done.stdout)
        self.assertFalse({"cap", "required"} & set(read["flat"]), read["flat"])

    def test_own_skills_stay_tracked_through_gitignore_negations(self) -> None:
        text = (rendered(own_skills="['review', 'deploy']") / ".gitignore").read_text()
        self.assertIn("\n!/.claude/skills/review\n!/.claude/skills/deploy\n", text)
        # agent:sync fills the pack block between the markers the template renders, so the negations stay last and win
        project = rendered(own_skills="['review', 'deploy']")
        ignore = project / ".gitignore"
        ignore.write_text(
            ignore.read_text().replace(
                "# <<< pack-declared", ".claude/skills/*\n# <<< pack-declared", 1
            )
        )
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        for name in ("review", "deploy", "installed"):
            (project / ".claude/skills" / name).mkdir(parents=True)
            (project / ".claude/skills" / name / "SKILL.md").write_text("x")
        ignored = lambda name: (
            subprocess.run(
                ["git", "check-ignore", "-q", f".claude/skills/{name}/SKILL.md"],
                cwd=project,
            ).returncode
            == 0
        )
        self.assertFalse(ignored("review") or ignored("deploy"))
        self.assertTrue(ignored("installed"))
        self.assertNotIn("!/.claude/skills", (rendered() / ".gitignore").read_text())

    def synced(self) -> test_pack_declared_lines.PackDeclaredLinesTest:
        """The pack-lines harness (fake apm, real mise task) on a project that ships own_skills."""
        harness = test_pack_declared_lines.PackDeclaredLinesTest("test_mise_lists_a_task_a_pack_ships")
        with patch(
            "tests.test_pack_declared_lines.render",
            return_value=rendered(own_skills="['review']", include_fnox=False),
        ):
            harness.setUp()
        (harness.pack / "gitignore.lines").unlink()
        return harness

    def test_policy_approves_every_spec_but_a_held_one(self) -> None:
        sys.path.insert(0, str(gatekeeper_scripts()))
        import gatekeeper as g

        rules = g.Policy((rendered() / ".gatekeeper.yml").read_text())

        def covered(path: str, labels: tuple[str, ...] = (), writer: bool = True) -> bool:
            issue = {"number": 1, "author": {"login": "someone"}, "labels": {"nodes": [{"name": name} for name in labels]}}
            with (
                patch.object(g, "writer", return_value=writer),
                patch.object(g, "throttle", return_value=None),
                patch.object(g, "touched", return_value=[path]),
            ):
                return g.policy_covers({"labels": {"nodes": []}}, issue, rules)

        self.assertTrue(covered("src/app.py"))
        self.assertTrue(covered("src/app.py", ("kind:enhancement",)))
        # the spec is held for an author without write access, and for a path a `spec: approval` level names
        self.assertFalse(covered("src/app.py", writer=False))
        self.assertFalse(covered("CODEOWNERS"))
        # a risk label, or `critical`'s paths, lets the spec pass: the owner holds the merge instead
        self.assertTrue(covered("src/app.py", ("risk:high",)))
        self.assertTrue(covered("src/app.py", ("risk:critical",)))
        self.assertTrue(covered(".github/workflows/ci.yml"))
        table = g.levels(rules)
        self.assertEqual("go", g.merge_for("high", True, table))
        self.assertEqual("approval", g.merge_for("critical", True, table))

    def test_approval_friction_choices(self) -> None:
        sys.path.insert(0, str(gatekeeper_scripts()))
        import gatekeeper as g

        def issue(labels: tuple[str, ...] = (), body: str = "") -> dict:
            return {
                "number": 2, "author": {"login": "writer"}, "body": body,
                "labels": {"nodes": [{"name": name} for name in labels]},
            }

        kinds = {
            "enhancement": issue(("kind:enhancement",)),
            "bug": issue((g.BUG,)),
            "follow-up": issue(body="Found while #1"),
        }
        expected = {
            "low": ({"auto": True}, {"enhancement", "bug", "follow-up"}, "`spec.auto: true` approves every spec"),
            "routine": ({"auto": ["bug", "follow-up", "sub-issue"]}, {"bug", "follow-up"}, "any other spec waits"),
            "manual": (None, set(), "With no `spec.auto`, every spec\nwaits for the owner."),
        }
        levels = []
        for choice, (spec, approved, sentence) in expected.items():
            with self.subTest(choice):
                project = rendered(approval_friction=choice)
                text = (project / ".gatekeeper.yml").read_text()
                self.assertEqual(spec, yaml.safe_load(text).get("spec"))
                self.assertIn(sentence, (project / ".agents/loop.md").read_text())
                rules = g.Policy(text)
                levels.append(g.levels(rules))
                with patch.object(g, "writer", return_value=True), patch.object(g, "touched", return_value=["src/a.py"]):
                    covered = {
                        kind for kind, found in kinds.items()
                        if g.policy_covers({"labels": {"nodes": []}}, found, rules)
                    }
                self.assertEqual(approved, covered)
        # the choice sets only which specs the policy approves, never what a risk level asks
        self.assertEqual([levels[0]] * 3, levels)
        self.assertEqual(("policy", "gates"), (levels[0]["low"]["spec"], levels[0]["low"]["merge"]))
        self.assertEqual(("approval", "gates"), (levels[0]["high"]["spec"], levels[0]["high"]["merge"]))
        self.assertEqual("approval", levels[0]["critical"]["merge"])

    def test_own_skills_survive_agent_sync_through_the_markers(self) -> None:
        harness = self.synced()
        harness.sync()  # no pack ships lines: the markers the template rendered must stay, or the next sync appends the block after the negations
        text = (harness.project / ".gitignore").read_text()
        self.assertLess(
            text.index("# >>> pack-declared"), text.index("!/.claude/skills/review")
        )
        (harness.pack / "gitignore.lines").write_text(".claude/skills/*\n")
        harness.sync()
        for name in ("review", "installed"):
            (harness.project / ".claude/skills" / name).mkdir(
                parents=True, exist_ok=True
            )
            (harness.project / ".claude/skills" / name / "SKILL.md").write_text("x")
        self.assertFalse(harness.ignored(".claude/skills/review/SKILL.md"))
        self.assertTrue(harness.ignored(".claude/skills/installed/SKILL.md"))

    def test_frozen_sync_does_not_tell_a_contributor_to_commit_installed_skills(
        self,
    ) -> None:
        harness = self.synced()
        installed = harness.project / ".claude/skills/installed/SKILL.md"
        installed.parent.mkdir(parents=True)
        installed.write_text("installed")
        done = harness.mise("run", "--skip-tools", "agent:sync", "--", "--frozen")
        self.assertEqual(1, done.returncode, done.stdout + done.stderr)
        self.assertIn("frozen agent configuration changed", done.stderr)
        self.assertNotRegex(
            done.stderr, r"(?i)commit the resulting|commit the installed"
        )

    def test_own_skills_must_be_a_list_of_literal_names(self) -> None:
        for bad in (
            "review",
            "['*']",
            "['a/b']",
            "['..']",
            "['!x']",
            '["a\\n!.env"]',
            "[null]",
            "[1]",
            "[[]]",
            "{review: false}",
            "['']",
        ):
            with self.subTest(bad):
                with self.assertRaises(subprocess.CalledProcessError):
                    rendered(own_skills=bad)
        for good in ("[]", "['review', 'deploy-2', 'a.b_c']"):
            with self.subTest(good):
                rendered(own_skills=good)

    def test_no_message_tells_a_contributor_to_commit_installed_skills(self) -> None:
        pattern = re.compile(
            r"commit (its|the) output|commit the installed|commit the resulting",
            re.IGNORECASE,
        )
        for path in [*(ROOT / "templates").rglob("*"), ROOT / "_pack_pin.sh"]:
            if path.is_file():
                self.assertIsNone(pattern.search(path.read_text(errors="ignore")), path)


class RenovateTiersTest(unittest.TestCase):
    def config(self, **answers: object) -> list[dict]:
        project = rendered(**answers)
        return json.loads((project / "renovate.json").read_text())["packageRules"]

    def test_renovate_tiers(self) -> None:
        rules = self.config()
        routine = [
            r
            for r in rules
            if r.get("description", "").startswith("Routine:")
            and "patch" in r.get("matchUpdateTypes", [])
        ]
        self.assertTrue(routine)
        for rule in routine:
            self.assertIs(True, rule["automerge"], rule["description"])
            self.assertNotIn("major", rule["matchUpdateTypes"])
            self.assertNotIn("risk:critical", rule.get("addLabels", []))
        critical = [r for r in rules if "risk:critical" in r.get("addLabels", [])]
        for rule in critical:
            self.assertIs(False, rule["automerge"], rule["description"])
        by_kind = {
            kind: [
                r
                for r in critical
                if r["description"].startswith(f"{kind}") or kind in r["description"]
            ]
            for kind in ("major", "0.x", "core runtime", "security-sensitive")
        }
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
        self.assertTrue(
            any(
                {"python", "uv", "node"} <= set(r.get("matchPackageNames", []))
                for r in critical
            )
        )
        # Renovate lets a later rule override an earlier one, so every critical rule follows every routine automerge rule
        last_routine = max(rules.index(r) for r in routine)
        for rule in critical:
            self.assertGreater(rules.index(rule), last_routine, rule["description"])
        sensitive = [r for r in critical if r.get("groupName") == "security-sensitive"]
        self.assertEqual(1, len(sensitive))  # one named list, edited in one place
        self.assertIn("cryptography", sensitive[0]["matchPackageNames"])

    @staticmethod
    def decide(
        rules: list[dict],
        manager: str,
        datasource: str,
        name: str,
        update: str,
        current: str = "1.2.3",
        file_name: str = "",
        dep_name: str | None = None,
    ) -> dict:
        """What Renovate decides for one update: every matching rule applies in order,
        accumulating addLabels across all matching rules while later scalars override earlier ones."""

        def match_file(pattern: str, path: str) -> bool:
            if pattern.startswith("/") and pattern.endswith("/"):
                return bool(re.search(pattern[1:-1], path))
            if pattern.startswith("**/"):
                tail = pattern[3:]
                return fnmatch.fnmatch(path, tail) or fnmatch.fnmatch(path, pattern)
            return fnmatch.fnmatch(path, pattern)

        def matches(rule: dict) -> bool:
            for field, value in (
                ("matchManagers", manager),
                ("matchDatasources", datasource),
                ("matchUpdateTypes", update),
            ):
                if field in rule and value not in rule[field]:
                    return False
            if "matchPackageNames" in rule and name not in rule["matchPackageNames"]:
                return False
            effective_dep = dep_name if dep_name is not None else name
            if "matchDepNames" in rule and effective_dep not in rule["matchDepNames"]:
                return False
            if "matchCurrentVersion" in rule and not re.match(
                rule["matchCurrentVersion"].strip("/"), current
            ):
                return False
            if "matchFileNames" in rule:
                patterns = rule["matchFileNames"]
                positive = [p for p in patterns if not p.startswith("!")]
                negated = [p[1:] for p in patterns if p.startswith("!")]
                if positive and not any(match_file(p, file_name) for p in positive):
                    return False
                if any(match_file(p, file_name) for p in negated):
                    return False
            return True

        decision: dict = {
            "automerge": False,
            "draftPR": False,
            "groupName": None,
            "separateMajorMinor": True,
            "labels": [],
        }
        for rule in rules:
            if "overridePackageName" in rule or not matches(rule):
                continue
            for key in ("automerge", "draftPR", "groupName", "separateMajorMinor"):
                if key in rule:
                    decision[key] = rule[key]
            for label in rule.get("addLabels", []):
                if label not in decision["labels"]:
                    decision["labels"].append(label)
        base_name = decision["groupName"] or (dep_name if dep_name is not None else name)
        slug = re.sub(r"[^a-z0-9]+", "-", base_name.lower()).strip("-")
        prefix = (
            "renovate/major-"
            if update == "major" and decision["separateMajorMinor"] is not False
            else "renovate/"
        )
        decision["branch"] = f"{prefix}{slug}"
        return decision

    def test_decisions_per_dependency(self) -> None:
        rules = self.config()
        critical = lambda d: "risk:critical" in d["labels"] and d["automerge"] is False
        for manager, datasource, name in (
            ("dockerfile", "docker", "alpine"),
            ("docker-compose", "docker", "postgres"),
            ("devcontainer", "docker", "alpine"),
            ("kubernetes", "docker", "nginx"),
            ("helm-values", "docker", "redis"),
        ):
            with self.subTest(manager):
                self.assertTrue(
                    critical(self.decide(rules, manager, datasource, name, "patch"))
                )
        self.assertTrue(
            critical(self.decide(rules, "mise", "github-releases", "uv", "patch"))
        )
        self.assertTrue(
            critical(self.decide(rules, "npm", "npm", "jsonwebtoken", "patch"))
        )
        self.assertTrue(critical(self.decide(rules, "npm", "npm", "left-pad", "major")))
        self.assertTrue(
            critical(self.decide(rules, "npm", "npm", "left-pad", "minor", "0.4.1"))
        )
        for manager, datasource, name in (
            ("npm", "npm", "left-pad"),
            ("github-actions", "github-tags", "actions/checkout"),
            ("pep621", "pypi", "requests"),
            ("cargo", "crate", "serde"),
        ):
            for update in ("pin", "digest"):
                with self.subTest((name, update)):
                    self.assertFalse(
                        self.decide(rules, manager, datasource, name, update)[
                            "automerge"
                        ]
                    )
        for update in ("patch", "minor"):
            npm_decision = self.decide(rules, "npm", "npm", "left-pad", update, file_name="package.json")
            self.assertIs(True, npm_decision["automerge"])
            self.assertEqual([], npm_decision["labels"])
            py_decision = self.decide(rules, "pep621", "pypi", "requests", update, file_name="pyproject.toml")
            self.assertIs(True, py_decision["automerge"])
            self.assertEqual([], py_decision["labels"])

    def test_agent_packages_un_drafted_and_automerge_while_template_stays_verify_draft(self) -> None:
        rules = self.config()
        pack_rules = [r for r in rules if r.get("groupName") == "agent packages"]
        self.assertEqual(1, len(pack_rules))
        self.assertIs(False, pack_rules[0]["separateMajorMinor"])

        # Agent-pack pins in apm.yml: 0.x patch, 0.x minor, and 1.x->2.x major all drop verify/risk:critical,
        # open as ready automerging PRs, and stay on renovate/agent-packages for the tag-pin lane.
        for label, update, current in (
            ("0.x patch", "patch", "0.37.123"),
            ("0.x minor", "minor", "0.37.123"),
            ("1.x->2.x major", "major", "1.2.3"),
        ):
            with self.subTest(pack_bump=label):
                d = self.decide(
                    rules,
                    "custom.regex",
                    "github-tags",
                    "kzarzycki/agent-skills",
                    update,
                    current=current,
                    file_name="apm.yml",
                    dep_name="kzarzycki/agent-skills/engineering",
                )
                self.assertNotIn("verify", d["labels"], d)
                self.assertNotIn("risk:critical", d["labels"], d)
                self.assertIs(False, d["draftPR"], d)
                self.assertIs(True, d["automerge"], d)
                self.assertEqual("renovate/agent-packages", d["branch"], d)

        # mise.toml tool bumps (both apm and ordinary tools) keep verify + risk:critical and stay out of agent-packages.
        for name, dep_name, update, current in (
            ("microsoft/apm", "github:microsoft/apm", "minor", "0.33.0"),
            ("microsoft/apm", "github:microsoft/apm", "major", "1.0.0"),
            ("uv", "uv", "patch", "0.9.0"),
        ):
            with self.subTest(mise_tool=(dep_name, update)):
                d = self.decide(
                    rules,
                    "mise",
                    "github-releases",
                    name,
                    update,
                    current=current,
                    file_name="mise.toml",
                    dep_name=dep_name,
                )
                self.assertIn("verify", d["labels"], d)
                self.assertIn("risk:critical", d["labels"], d)
                self.assertIs(True, d["draftPR"], d)
                self.assertIs(False, d["automerge"], d)
                self.assertNotEqual("agent packages", d["groupName"], d)
                self.assertNotEqual("renovate/agent-packages", d["branch"], d)

        # Copier template patch & major keep verify, draftPR: true, automerge: false.
        for update, current in (("patch", "0.36.0"), ("major", "1.0.0")):
            with self.subTest(copier=update):
                d = self.decide(
                    rules,
                    "copier",
                    "git-tags",
                    "https://github.com/kzarzycki/project-templates",
                    update,
                    current=current,
                    file_name=".copier-answers.yml",
                )
                self.assertIn("verify", d["labels"], d)
                self.assertIs(True, d["draftPR"], d)
                self.assertIs(False, d["automerge"], d)

        # Ordinary npm/python majors keep verify and risk:critical.
        for manager, datasource, name, file_name in (
            ("npm", "npm", "left-pad", "package.json"),
            ("pep621", "pypi", "requests", "pyproject.toml"),
        ):
            with self.subTest(ordinary_major=name):
                d = self.decide(
                    rules,
                    manager,
                    datasource,
                    name,
                    "major",
                    current="1.2.3",
                    file_name=file_name,
                )
                self.assertIn("verify", d["labels"], d)
                self.assertIn("risk:critical", d["labels"], d)
                self.assertIs(True, d["draftPR"], d)
                self.assertIs(False, d["automerge"], d)

    def test_no_automerge_without_a_verifier_gate(self) -> None:
        for answers in ({"loop": False}, {"include_agent_layer": False}):
            with self.subTest(answers):
                project = render("software/python", **answers)
                self.assertFalse((project / ".gatekeeper.yml").exists())
                rules = json.loads((project / "renovate.json").read_text())[
                    "packageRules"
                ]
                self.assertFalse(
                    [r for r in rules if r.get("automerge") is True], answers
                )
                self.assertFalse(
                    self.decide(rules, "npm", "npm", "left-pad", "patch")["automerge"]
                )

    def test_renovate_tiers_hold_with_the_agent_layer_off(self) -> None:
        json.loads((rendered(include_agent_layer=False) / "renovate.json").read_text())


if __name__ == "__main__":
    unittest.main()
