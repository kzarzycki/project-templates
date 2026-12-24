from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


class VersionContractTest(unittest.TestCase):
    def text(self, path: str) -> str:
        return (ROOT / path).read_text()

    def test_plugin_version_is_the_release_being_tagged(self) -> None:
        # Copier resolves a git source to its latest tag, so the release tag
        # (vX.Y.Z) must match this version.
        plugin = json.loads(self.text(".claude-plugin/plugin.json"))

        self.assertEqual("0.5.0", plugin["version"])

    def test_the_template_sets_no_pack_version(self) -> None:
        # The version a project runs is the project's: pinned once at generation, then moved by Renovate.
        self.assertNotIn("engineering_capability_ref", self.text("copier.yml"))
        self.assertNotRegex(self.text("templates/_base/_apm_yml.part"), r"ref:")
        self.assertNotRegex(self.text("templates/_base/_renovate.json.jinja"), r"engineering|matchStrings")

    def test_every_migration_is_above_the_newest_release_a_project_can_come_from(self) -> None:
        # Copier runs a migration only for old _commit < version <= new _commit; 0.6.0 once sat below every real tag.
        latest_release = (0, 14, 2)  # v0.14.2, the newest tag when the migration was written; bump only with a later migration
        # Below the next minor too: a -dev tag of 0.15.0 sorts below 0.15.0 and would skip a migration set to it.
        # A migration with no version (a plain command, or `when:` on a stage) runs on every update, so no tag skips it.
        migrations = [m for m in yaml.safe_load(self.text("copier.yml"))["_migrations"] if isinstance(m, dict) and "version" in m]
        self.assertGreaterEqual(len(migrations), 2)
        for migration in migrations:
            version = tuple(map(int, migration["version"].split(".")))
            self.assertGreater(version, latest_release)
            self.assertLess(version, (0, 15, 0))

    def test_templates_call_no_forwarder_path(self) -> None:
        # The engineering-loop forwarders go away with the next major; only nightly.py lives there.
        forwarders = re.compile(
            r"engineering-loop/scripts/(?!nightly\.py)\w+\.py"
        )
        for path in [*(ROOT / "templates").rglob("*"), ROOT / "README.md"]:
            if path.is_file():
                self.assertIsNone(forwarders.search(path.read_text(errors="ignore")), path)

    def test_default_runtimes_use_current_stable_or_lts_lines(self) -> None:
        copier = self.text("copier.yml")

        for name, version in (
            ("python_version", "3.14"),
            ("node_version", "24"),
            ("java_version", "25"),
            ("terraform_version", "1.15.8"),
        ):
            block = re.search(rf"^{name}:\n(?:(?:  ).*\n)+", copier, re.MULTILINE)
            self.assertIsNotNone(block)
            self.assertIn(f'default: "{version}"', block.group(0))

    def test_mise_tools_are_qualified_and_do_not_float(self) -> None:
        mise_sources = list((ROOT / "templates").rglob("mise.toml.jinja"))
        mise_sources.extend((ROOT / "templates").rglob("_mise_tools.part"))
        combined = "\n".join(path.read_text() for path in mise_sources)

        self.assertNotIn('= "latest"', combined)
        self.assertIn('uv = "0.11.29"', combined)
        self.assertIn('pre-commit = "4.6.0"', combined)
        self.assertIn('tflint = "0.63.1"', combined)
        self.assertIn(
            'gradle = "9.6.1"', self.text("templates/_lang/java/_mise_tools.part")
        )

    def test_generated_workflows_pin_current_actions(self) -> None:
        expected = {
            "actions/checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1",  # pragma: allowlist secret
            "actions/cache": "55cc8345863c7cc4c66a329aec7e433d2d1c52a9",  # pragma: allowlist secret
            "actions/setup-python": "ece7cb06caefa5fff74198d8649806c4678c61a1",  # pragma: allowlist secret
            "actions/setup-node": "820762786026740c76f36085b0efc47a31fe5020",  # pragma: allowlist secret
            "actions/setup-java": "03ad4de0992f5dab5e18fcb136590ce7c4a0ac95",  # pragma: allowlist secret
            "astral-sh/setup-uv": "20cfd1bf945f4377ade1205e4dbc17946fc9a30d",  # pragma: allowlist secret
            "jdx/mise-action": "c2a87611a18de5b3828c5652fe268e992400cb5c",  # pragma: allowlist secret
            "lycheeverse/lychee-action": "e7477775783ea5526144ba13e8db5eec57747ce8",  # pragma: allowlist secret
            "hashicorp/setup-terraform": "dfe3c3f87815947d99a8997f908cb6525fc44e9e",  # pragma: allowlist secret
            "terraform-linters/setup-tflint": "6e1e0642c0289bd619021bf6b34e3c08ed1e005a",  # pragma: allowlist secret
        }
        workflow_sources = [ROOT / ".github/workflows/ci.yml"]
        workflow_sources.extend((ROOT / "templates").rglob("*.yml.jinja"))
        workflow_sources.extend((ROOT / "examples").rglob("*.yml"))
        uses = re.findall(
            r"uses:\s*([^@\s]+)@([^\s#]+)",
            "\n".join(path.read_text() for path in workflow_sources),
        )

        for action, ref in uses:
            if action in expected:
                self.assertEqual(expected[action], ref, action)
        for action in expected:
            self.assertIn(action, {name for name, _ in uses})

    def test_root_ci_pins_its_toolchain(self) -> None:
        workflow = self.text(".github/workflows/ci.yml")

        self.assertIn("permissions: {}\n", workflow)  # each job names its own (ghalint's job_permissions)
        self.assertIn("    permissions:\n      contents: read\n", workflow)
        checkout = re.search(
            r"actions/checkout@[^\n]+\n(?:(?:        ).*\n)+", workflow
        )
        self.assertIsNotNone(checkout)
        self.assertIn("persist-credentials: false", checkout.group(0))
        for expected in (
            'version: "0.11.29"',
            "uv tool install copier==9.17.0",
            "uv tool install pre-commit==4.6.0",
            "mise exec terraform@1.15.8 tflint@0.63.1 --",
            'java-version: "25"',
        ):
            self.assertIn(expected, workflow)

    def test_pre_commit_hooks_use_current_releases(self) -> None:
        base = self.text("templates/_base/_precommit.yml.jinja")
        python = self.text("templates/_lang/python/_precommit.yml.jinja")
        authoring = self.text(
            "templates/authoring/content/.pre-commit-config.yaml.jinja"
        )

        for revision in (
            "v6.0.0",
            "v1.5.0",
            "v8.30.1",
            "v4.4.0",
            "v1.7.12",
            "v1.27.0",
        ):
            self.assertIn(f"rev: {revision}", base)
        self.assertIn("rev: v0.15.22", python)
        self.assertIn("rev: v0.49.1", authoring)

    def test_each_linter_is_pinned_once_and_gitleaks_alike_in_both_places(self) -> None:
        # A linter's version is its hook repo's rev; mise.toml pins only the tools a task or a local hook runs. gitleaks is
        # both: the hook reads files, check:secrets the branch's history.
        tools = self.text("templates/_base/_mise_tools.part")
        shared = self.text("templates/_base/_precommit.yml.jinja")
        own = self.text("templates/_base/_precommit_hooks.yml.jinja")

        for tool in ("pre-commit-hooks", "detect-secrets", "conventional-pre-commit", "actionlint", "zizmor"):
            self.assertNotRegex(tools, rf'(?m)^"?(pipx:)?{tool}"? = ', tool)
        self.assertEqual(1, tools.count('ghalint = "1.6.0"'))  # it ships no hook
        self.assertEqual(1, tools.count('gitleaks = "8.30.1"'))
        self.assertIn("repo: https://github.com/gitleaks/gitleaks\n    rev: v8.30.1\n", shared)
        self.assertNotIn("rev: v", own)
        self.assertEqual(["local"], re.findall(r"repo: (\S+)", own))

    def test_java_build_uses_current_qualified_releases(self) -> None:
        build = self.text("templates/_lang/java/_build.gradle.kts.jinja")
        wrapper = self.text(
            "templates/software/java/gradle/wrapper/gradle-wrapper.properties"
        )

        self.assertIn('version "8.8.0"', build)
        self.assertIn("junit-bom:6.1.2", build)
        self.assertIn('googleJavaFormat("1.35.0")', build)
        self.assertIn("gradle-9.6.1-bin.zip", wrapper)

    def test_node_dependencies_start_at_current_qualified_releases(self) -> None:
        for path in (
            "templates/_lang/node/_package.json.jinja",
            "templates/ai/mcp/{% if language == 'node' %}package.json{% endif %}.jinja",
        ):
            package = self.text(path)
            for dependency in (
                '"@biomejs/biome": "^2.5.4"',
                '"@types/node": "^24.13.3"',
                '"@vitest/coverage-v8": "^4.1.10"',
                '"typescript": "^7.0.2"',
                '"vitest": "^4.1.10"',
            ):
                self.assertIn(dependency, package)

        mcp = self.text(
            "templates/ai/mcp/{% if language == 'node' %}package.json{% endif %}.jinja"
        )
        self.assertIn('"@modelcontextprotocol/sdk": "^1.29.0"', mcp)

        tsconfig = self.text("templates/_lang/node/_tsconfig.json")
        self.assertIn('"allowImportingTsExtensions": true', tsconfig)

        biome = self.text("templates/_lang/node/_biome.json")
        self.assertIn("https://biomejs.dev/schemas/2.5.4/schema.json", biome)
        self.assertIn('"rules": { "preset": "recommended" }', biome)
        self.assertNotIn('"recommended": true', biome)

    def test_python_mcp_sdk_uses_current_qualified_minor(self) -> None:
        template = self.text(
            "templates/ai/mcp/{% if language == 'python' %}pyproject.toml{% endif %}.jinja"
        )
        example = self.text("examples/agent-layer-mvp/pyproject.toml")

        self.assertIn('"mcp>=1.28,<2"', template)
        self.assertIn('"mcp>=1.28,<2"', example)

    def test_python_dependency_floors_match_qualified_releases(self) -> None:
        python = self.text("templates/_lang/python/_pyproject.toml.jinja")
        mcp = self.text(
            "templates/ai/mcp/{% if language == 'python' %}pyproject.toml{% endif %}.jinja"
        )
        example = self.text("examples/agent-layer-mvp/pyproject.toml")
        dbt = self.text("templates/data/dbt/pyproject.toml.jinja")

        for project in (python, mcp, example):
            for requirement in (
                "setuptools>=83",
                "pytest>=9.1",
                "pytest-cov>=7.1",
                "diff-cover>=10.3",
                "ruff>=0.15.22",
            ):
                self.assertIn(requirement, project)
        for requirement in (
            "dbt-core>=1.12,<2",
            "dbt-snowflake>=1.12,<2",
            "sqlfluff>=4.2,<5",
            "sqlfluff-templater-dbt>=4.2,<5",
        ):
            self.assertIn(requirement, dbt)


if __name__ == "__main__":
    unittest.main()
