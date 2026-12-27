"""Each project type generates the YAML loop layout the pack reads (#252), and nothing reads the old docs/agents/ paths.

The pack at the template's floor (PACK_REF, GATEKEEPER_REF) loads every generated .gatekeeper.yml and .agents/loop.yml
with its own loaders, which refuse a key or value they don't know and say `ignored:` or `deprecated:` for one it dropped.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.test_agent_layer_generation import (
    LEAVES,
    PACK_REF,
    ROOT,
    gatekeeper_scripts,
    isolated_agent_env,
    mise_config,
    pinned_pack,
    render,
    run_mise_task,
)
from tests.test_yaml_layout_migration import FLOOR, loop_config

LOOP_FILES = (".gatekeeper.yml", ".agents/loop.yml", ".agents/guards.yml", ".agents/loop.md", "docs/coding-standards.md")
# The project types whose seed narrows CI's check, with CI on: the ones that had an `Affected tests:` line.
NARROWED = {"software/python", "software/node", "software/java", "ai/mcp"}
# The tracker's components by type, as templates/_loop/_components.jinja lists them, then the shared two.
COMPONENTS = {
    "ai/mcp": ["area:server", "area:tests"],
    "ai/skills": ["area:skill"],
    "apple/xcode": ["area:app", "area:packages"],
    "authoring/content": ["area:content"],
    "data/dbt": ["area:models"],
    "infra/terraform": ["area:infra"],
    "software/java": ["area:src", "area:tests"],
    "software/node": ["area:src", "area:tests"],
    "software/python": ["area:src", "area:tests"],
}
PROBE = (
    "import json, sys; sys.path.insert(0, sys.argv[1]); import gatekeeper as g\n"
    "text = open(sys.argv[2]).read()\n"
    "s = g.settings(g.Policy(text), strict=True)\n"
    "print(json.dumps({'gate': g.check_setting(g.Policy(text), 'gate'), 'affected': g.narrowing(g.Policy(text)),"
    " 'risk': s.get('risk'), 'land': s.get('land'), 'flat': {k: v for k, v in s.items() if k not in ('risk', 'land', 'tracker', 'spec', 'bot')},"
    " 'components': list(g.tracker_settings(text).get('components', {}))}))"
)


def pack_reads(project: Path) -> tuple[dict, list[str]]:
    """What the floor's gatekeeper reads from the project's .gatekeeper.yml, and the stderr lines it printed."""
    done = subprocess.run(
        ["uv", "run", "-q", "--with", "PyYAML==6.0.3", "python", "-c", PROBE, str(gatekeeper_scripts()),
         str(project / ".gatekeeper.yml")],
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return yaml.safe_load(done.stdout), done.stderr.splitlines()


class YamlLayoutTest(unittest.TestCase):
    def test_the_tests_pin_the_templates_floor(self) -> None:
        self.assertEqual(FLOOR, PACK_REF)
        self.assertIn(f"FLOOR={FLOOR}\n", (ROOT / "_pack_pin.sh").read_text())
        self.assertIn(FLOOR, (ROOT / "README.md").read_text())

    def test_each_type_generates_the_yaml_layout_with_the_loop_on_and_none_of_it_off(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                for name in LOOP_FILES:
                    self.assertTrue((project / name).is_file(), name)
                self.assertFalse((project / "docs/agents").exists())
                self.assertTrue((project / ".agents/scripts/cloud-setup.sh").is_file())
                self.assertFalse((project / ".claude/claude-cloud-setup.sh").exists())
                ignored = (project / ".gitignore").read_text().splitlines()
                self.assertIn(".agents/*.local.yml", ignored)
                self.assertIn(".agents/loop.local.md", ignored)
                # No principles section joins AGENTS.md (dropped from the spec).
                self.assertNotRegex((project / "AGENTS.md").read_text(), r"(?im)^#+ .*principles")
                off = render(project_type, loop=False, **answers)
                for name in LOOP_FILES:
                    self.assertFalse((off / name).exists(), name)
                self.assertFalse((off / "docs/agents").exists())
                self.assertNotIn("lint:loop-config", mise_config(off)["tasks"])

    def test_the_floor_pack_loads_each_seed_with_no_ignored_or_deprecated_line(self) -> None:
        for project_type, answers in LEAVES:
            for extra in ({}, {"merge_queue": True}, {"include_ci": False}):
                with self.subTest(project_type=project_type, **answers, **extra):
                    project = render(project_type, **answers, **extra)
                    read, stderr = pack_reads(project)
                    self.assertEqual([], [line for line in stderr if line.startswith(("ignored:", "deprecated:"))], stderr)
                    self.assertEqual("mise run check:all", read["gate"])
                    narrowed = project_type in NARROWED and extra.get("include_ci", True)
                    self.assertEqual("mise run test:affected" if narrowed else None, read["affected"])
                    self.assertEqual(
                        {"levels": [
                            {"name": "low"},
                            {"name": "high", "label": "risk:high", "when": {"verifier": True, "paths": ["CODEOWNERS"]},
                             "spec": "approval", "merge": "gates"},
                            {"name": "critical", "label": "risk:critical",
                             "when": {"paths": [".github/**", ".gatekeeper.yml", ".agents/loop.*"]}, "merge": "approval"},
                        ]},
                        read["risk"],
                    )
                    self.assertEqual({"queue": "github"} if extra.get("merge_queue") else None, read["land"] or None)
                    # no project gets a `loop.ci` (#242), with CI or without
                    self.assertFalse({"cap", "required", "ci"} & set(read["flat"]), read["flat"])  # no `loop:` section: the pass budget is .agents/loop.yml's workflow.max_passes (#4832)
                    self.assertNotRegex((project / ".gatekeeper.yml").read_text(), r"(?m)^\s*ci:")
                    self.assertEqual([*COMPONENTS[project_type], "area:tooling", "area:docs"], read["components"])
                    checked = loop_config(project, "check")
                    self.assertEqual(0, checked.returncode, checked.stdout + checked.stderr)
                    self.assertIn(".agents/loop.yml", checked.stdout)
                    self.assertIn(".gatekeeper.yml", checked.stdout)
                    # .agents/loop.yml names no model id: its keys are commented examples but the branch globs, so the pack's defaults apply
                    self.assertEqual({"workflow": {"max_passes": 3}}, yaml.safe_load((project / ".agents/loop.yml").read_text()))
                    self.assertEqual({"ignore_branches": ["spike/*", "project/*"]}, yaml.safe_load((project / ".agents/guards.yml").read_text()))
                    self.assertNotRegex((project / ".agents/loop.yml").read_text(), r"(?i)claude-(opus|sonnet|haiku|fable)|gpt-\d|gemini-\d")

    def test_the_seed_ships_verified_bot_lanes_and_never_exempts_a_third_party_bot(self) -> None:
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                text = (project / ".gatekeeper.yml").read_text()
                bot = yaml.safe_load(text)["bot_lanes"]
                self.assertEqual("required", bot["pack-bump"]["verifier"])
                self.assertEqual("claude/ready-pack-bump-", bot["pack-bump"]["branch"])
                self.assertEqual(["apm.yml", "apm.lock.yaml", ".agents/skills/**", ".claude/**"], bot["pack-bump"]["paths"])
                self.assertEqual("tag-pin", bot["renovate-pack-bump"]["verifier"])
                self.assertEqual("renovate/agent-packages", bot["renovate-pack-bump"]["branch"])
                self.assertEqual(["evidence"], bot["renovate-pack-bump"]["waive"])
                self.assertEqual(["apm.yml", "apm.lock.yaml", ".agents/skills/**", ".claude/**"], bot["renovate-pack-bump"]["paths"])
                self.assertEqual("required", bot["renovate"]["verifier"])
                self.assertEqual("renovate/", bot["renovate"]["branch"])
                self.assertEqual(["issue", "evidence"], bot["renovate"]["waive"])
                self.assertIn("uv.lock", bot["renovate"]["paths"])
                self.assertNotRegex(text, r"(?m)^\s*verifier:\s*exempt")
                checked = loop_config(project, "check")
                self.assertEqual(0, checked.returncode, checked.stdout + checked.stderr)

    def test_lint_loop_config_runs_on_commit_and_in_check_lint(self) -> None:
        project = render()
        hooks = {hook["id"]: hook for repo in yaml.safe_load((project / ".pre-commit-config.yaml").read_text())["repos"]
                 for hook in repo["hooks"]}
        hook = hooks["lint:loop-config"]
        self.assertEqual("mise run lint:loop-config --", hook["entry"])
        self.assertFalse(hook["pass_filenames"])
        for path, runs in ((".gatekeeper.yml", True), (".agents/loop.yml", True), (".agents/loop.local.yml", True),
                           (".agents/loop.md", False), ("x/.gatekeeper.yml", False)):
            self.assertEqual(runs, bool(re.search(hook["files"], path)), path)
        task = mise_config(project)["tasks"]["lint:loop-config"]["run"]
        self.assertIn("checker=.agents/skills/omnigent-agents/scripts/loop_config.py", task)
        self.assertTrue(list(pinned_pack().glob("*/skills/omnigent-agents/scripts/loop_config.py")))

    def test_lint_loop_config_without_the_pack_fails_naming_agent_sync_only_in_a_loop_repo(self) -> None:
        # a render has no vendored pack: the checker is missing, as in a project that was never synced
        project = render()
        env = isolated_agent_env(project)
        failed = run_mise_task(project, env, "lint:loop-config")
        self.assertEqual(1, failed.returncode, failed.stdout + failed.stderr)
        self.assertIn("loop_config.py is missing", failed.stderr)
        self.assertIn("run mise run agent:sync", failed.stderr)
        (project / ".gatekeeper.yml").unlink()
        quiet = run_mise_task(project, env, "lint:loop-config")
        self.assertEqual(0, quiet.returncode, quiet.stdout + quiet.stderr)
        self.assertNotIn("agent:sync", quiet.stdout + quiet.stderr)

    def test_generation_vendors_the_pack_before_the_first_commit_and_an_update_does_not(self) -> None:
        # _post_gen.sh run by copier on copy: a mise that logs its calls, so the order is the script's own
        for operation, vendors in (("copy", True), ("update", False)):
            with self.subTest(operation=operation):
                project = render()
                scratch = Path(tempfile.mkdtemp(prefix="post-gen-"))
                self.addCleanup(shutil.rmtree, scratch, True)
                log = scratch / "mise.log"
                (scratch / "mise").write_text('#!/bin/sh\necho "$*" >> "$MISE_LOG"\n')
                (scratch / "mise").chmod(0o755)
                env = {**os.environ, "PATH": f"{scratch}{os.pathsep}{os.environ['PATH']}", "MISE_LOG": str(log),
                       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
                done = subprocess.run(["bash", str(ROOT / "_post_gen.sh"), "software/python", "python", operation, "main"],
                                      cwd=project, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                self.assertEqual(0, done.returncode, done.stdout + done.stderr)
                calls = log.read_text().splitlines()
                self.assertEqual(vendors, "run --quiet agent:sync" in calls, calls)
                if vendors:
                    self.assertIn("engineering pack vendored", done.stdout)
                    self.assertLess(calls.index("install"), calls.index("run --quiet agent:sync"))
                    commit = next(i for i, call in enumerate(calls) if call.startswith("exec -- git commit"))
                    self.assertLess(calls.index("run --quiet agent:sync"), commit)

    def test_nothing_reads_the_old_docs_agents_paths(self) -> None:
        # every generated file of every type (the README section, the issue forms, the workflows, the mise tasks, the
        # affected-tests selector and every comment) names the new files
        for project_type, answers in LEAVES:
            with self.subTest(project_type=project_type, **answers):
                project = render(project_type, **answers)
                found = [
                    str(path.relative_to(project)) for path in project.rglob("*")
                    if path.is_file() and ".git" not in path.relative_to(project).parts
                    and re.search(r"docs/agents|claude-cloud-setup\.sh|issue-tracker\.md|gatekeeper\.md\b", path.read_text(errors="ignore"))
                ]
                self.assertEqual([], found)
        readme = render().joinpath("README.md").read_text()
        section = readme.split("## Engineering loop\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn("`.gatekeeper.yml`", section)


# a project already on the YAML layout whose loop.yml names the old setup script, with a comment that must survive
SETUP_LOOP_YML = (
    "# The loop's operational config.\n"
    "backend: omnigent\n"
    "cloud:\n"
    "  # the repo's own setup, run before each cloud session\n"
    "  setup_script: {quote}{old}{quote}  # kept in sync by hand\n"
    "  worker: claude-cloud\n"
)


class SetupMoveTest(unittest.TestCase):
    """#302: `finish` after a move of the cloud setup script repoints loop.yml's machine-read key and names the rest."""

    def finish(self, old: str, loop_yml: str | None, files: dict[str, str] | None = None) -> tuple[Path, str]:
        """_yaml_layout.py finish in a project whose `old` setup script convert moved, as copier runs it after the merge."""
        project = Path(tempfile.mkdtemp(prefix="setup-move-"))
        self.addCleanup(shutil.rmtree, project, True)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        for name, text in {**(files or {}), **({".agents/loop.yml": loop_yml} if loop_yml is not None else {})}.items():
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text(text)
        (project / old).parent.mkdir(parents=True, exist_ok=True)
        (project / old).write_text("#!/bin/bash\necho ours\n")
        (project / ".agents/scripts").mkdir(parents=True, exist_ok=True)
        (project / ".agents/scripts/cloud-setup.sh").write_text("#!/bin/bash\necho template\n")  # the merge's render
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        stash = project / ".copier-yaml-layout"
        stash.mkdir()
        (stash / "converted.json").write_text(json.dumps({"converted": [old], "carried": [], "tracker": None}))
        (stash / "cloud-setup.sh").write_text("#!/bin/bash\necho ours\n")
        done = subprocess.run(
            ["python3", str(ROOT / "_yaml_layout.py"), "finish", str(ROOT)], cwd=project, capture_output=True, text=True
        )
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        return project, done.stdout + done.stderr

    def test_setup_script_in_loop_yml_follows_the_moved_script(self) -> None:
        for old in (".claude/cloud-setup.sh", ".claude/claude-cloud-setup.sh"):
            for quote in ("", '"', "'"):
                with self.subTest(old=old, quote=quote):
                    project, output = self.finish(old, SETUP_LOOP_YML.format(old=old, quote=quote))
                    self.assertEqual(
                        SETUP_LOOP_YML.format(old=".agents/scripts/cloud-setup.sh", quote=quote),
                        (project / ".agents/loop.yml").read_text(),
                    )
                    self.assertIn(f".agents/loop.yml: cloud.setup_script {old} → .agents/scripts/cloud-setup.sh", output)
                    self.assertFalse((project / old).exists())
                    self.assertNotIn("      .agents/loop.yml:", output)  # not listed as still naming an old path

    def test_setup_script_elsewhere_or_absent_is_left_alone(self) -> None:
        own = SETUP_LOOP_YML.format(old="scripts/setup.sh", quote="")
        project, output = self.finish(".claude/cloud-setup.sh", own)
        self.assertEqual(own, (project / ".agents/loop.yml").read_text())
        self.assertNotIn("cloud.setup_script", output)
        project, output = self.finish(".claude/cloud-setup.sh", None)
        self.assertFalse((project / ".agents/loop.yml").exists())

    def test_setup_script_it_cant_rewrite_alone_is_named_for_the_owner(self) -> None:
        # a flow mapping: no `setup_script:` line to rewrite, so the file stays and the key is named
        text = "cloud: {setup_script: .claude/cloud-setup.sh, worker: claude-cloud}\n"
        project, output = self.finish(".claude/cloud-setup.sh", text)
        self.assertEqual(text, (project / ".agents/loop.yml").read_text())
        self.assertIn(
            ".agents/loop.yml's cloud.setup_script names .claude/cloud-setup.sh, which moved: set it to .agents/scripts/cloud-setup.sh",
            output,
        )

    def test_old_setup_refs_in_hooks_prose_and_tests_are_named(self) -> None:
        refs = {
            ".claude/hooks/cloud-docker.sh": "#!/bin/bash\nbash .claude/cloud-setup.sh\n",
            ".apm/hooks/cloud-docker.sh": "#!/bin/bash\nbash .claude/cloud-setup.sh\n",
            "docs/cloud.md": "Run `.claude/claude-cloud-setup.sh` first.\n",
            "tests/test_setup.py": "SETUP = '.claude/cloud-setup.sh'\n",
            "src/unrelated.py": "print('nothing to see')\n",
        }
        project, output = self.finish(".claude/cloud-setup.sh", SETUP_LOOP_YML.format(old=".claude/cloud-setup.sh", quote=""), refs)
        listed = output.split("which the update doesn't rewrite:\n", 1)[1].splitlines()
        self.assertEqual(
            [
                "      .apm/hooks/cloud-docker.sh: .claude/cloud-setup.sh",
                "      .claude/hooks/cloud-docker.sh: .claude/cloud-setup.sh",
                "      docs/cloud.md: .claude/claude-cloud-setup.sh",
                "      tests/test_setup.py: .claude/cloud-setup.sh",
            ],
            listed,
        )
        self.assertEqual(refs[".claude/hooks/cloud-docker.sh"], (project / ".claude/hooks/cloud-docker.sh").read_text())


if __name__ == "__main__":
    unittest.main()
