from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.test_agent_layer_generation import mise_config, render

CLONE_HOOK_TYPES = "-t pre-commit -t commit-msg -t pre-push"  # what every clone gets: nothing a clone itself runs
HOOK_TYPES = f"{CLONE_HOOK_TYPES} -t post-checkout"
TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


class CloudPrecommitGuardsTest(unittest.TestCase):
    def test_cloud_setup_installs_all_hook_types_and_a_template_dir(self) -> None:
        # .agents/scripts/cloud-setup.sh (#252, was .claude/claude-cloud-setup.sh), the loop on or off
        for loop in (True, False):
            with self.subTest(loop=loop):
                project = render(include_agent_layer=True, loop=loop)
                self.assertFalse((project / ".claude" / "claude-cloud-setup.sh").exists())
                script = (project / ".agents" / "scripts" / "cloud-setup.sh").read_text()
                self.assertIn('git config --global init.templateDir "$HOME/.git-template"', script)
                self.assertIn(f'mise exec -- pre-commit init-templatedir "$HOME/.git-template" {CLONE_HOOK_TYPES}\n', script)
                self.assertIn(f"mise exec -- pre-commit install {CLONE_HOOK_TYPES}\n", script)
                self.assertIn("mise exec -- pre-commit install --allow-missing-config -t post-checkout\n", script)
                self.assertLess(script.index("mise install"), script.index("init.templateDir"))
                self.assertIn("mise exec -- pre-commit install-hooks", script)  # the snapshot holds the hooks' tools
                self.assertIn("apt_pkg_installed()", script)
                self.assertIn("ensure_apt_packages()", script)

    def test_setup_dev_installs_all_hook_types(self) -> None:
        task = mise_config(render())["tasks"]["setup:dev"]
        self.assertIn(f"pre-commit install --allow-missing-config --install-hooks {HOOK_TYPES}", task["run"])

    def test_every_project_type_installs_post_checkout(self) -> None:
        configs = list(TEMPLATES.glob("*/*/.pre-commit-config.yaml.jinja"))
        self.assertGreater(len(configs), 8)
        for config in configs:
            with self.subTest(config):
                self.assertIn("{% if include_mise %}, post-checkout{% endif %}]", next(l for l in config.read_text().splitlines() if "default_install_hook_types" in l))
        tasks = [*TEMPLATES.glob("_lang/*/_mise_tasks.part"), *TEMPLATES.glob("*/*/mise.toml.jinja")]
        installs = [line for path in tasks for line in path.read_text().splitlines() if "pre-commit install -" in line]
        self.assertGreater(len(installs), 7)
        for line in installs:
            self.assertIn(HOOK_TYPES, line)

    def test_documented_installs_pass_a_checkout_and_refuse_a_commit_without_the_config(self) -> None:
        # without mise, where the README shows pre-commit directly; ai/skills and data/dbt show it either way
        without = {"include_mise": False}
        for project_type, answers in (("software/python", without), ("software/node", without), ("software/java", without),
                                      ("authoring/content", without), ("apple/xcode", without), ("ai/mcp", without),
                                      ("ai/skills", without), ("data/dbt", without), ("ai/skills", {}), ("data/dbt", {})):
            with self.subTest(project_type, **answers):
                project = render(project_type, **answers)
                installs = [line for line in (project / "README.md").read_text().splitlines() if line.startswith("pre-commit install")]
                self.assertTrue(installs)
                env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PRE_COMMIT_"))}
                env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")

                def run(command: str) -> int:
                    return subprocess.run(command, shell=True, cwd=project, env=env, capture_output=True).returncode

                self.assertEqual(0, run("git init -q && git commit -q --allow-empty -m init"))
                for line in installs:
                    self.assertEqual(0, run(line), line)
                # the post-checkout hook is mise's agent:sync: none without mise
                self.assertEqual(answers != without, (project / ".git/hooks/post-checkout").is_file())
                (project / ".pre-commit-config.yaml").unlink()
                self.assertEqual(0, run("git checkout -q -b other"))
                self.assertNotEqual(0, run("git commit -q --allow-empty -m x"))

    def _hooks(self, **answers: object) -> dict[str, dict]:
        config = yaml.safe_load((render(**answers) / ".pre-commit-config.yaml").read_text())
        return {hook["id"]: hook for repo in config["repos"] for hook in repo["hooks"]}

    def test_agent_layer_wires_push_guards_on_pre_push(self) -> None:
        hooks = self._hooks(include_agent_layer=True)
        for name in ("push_merge_guard", "hold_guard"):
            hook = hooks[name]
            self.assertEqual(hook["stages"], ["pre-push"])
            self.assertEqual(hook["language"], "system")
            self.assertIs(hook["pass_filenames"], False)
            self.assertIs(hook["always_run"], True)
            self.assertIn(f".agents/skills/guards/scripts/{name}.py", hook["entry"])
            self.assertIn(f".claude/skills/guards/scripts/{name}.py", hook["entry"])
            self.assertIn("--git-pre-push", hook["entry"])
            self.assertNotIn("unset $(git rev-parse --local-env-vars)", hook["entry"])

    def _push(
        self, entry: str, *, policy: bool, guard: bool, guard_dir: str = ".agents/skills/guards/scripts"
    ) -> subprocess.CompletedProcess[str]:
        """A guard hook's entry run in a scratch git repo, with or without .gatekeeper.yml and the guard script."""
        repo = Path(tempfile.mkdtemp(prefix="push-guard-"))
        self.addCleanup(shutil.rmtree, repo, True)
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        if policy:
            (repo / ".gatekeeper.yml").write_text("checks:\n  gate: mise run check:all\n")
        if guard:
            name = Path(entry.split("f=", 1)[1].split(";", 1)[0]).name
            path = repo / guard_dir / name
            path.parent.mkdir(parents=True)
            path.write_text("import sys\nprint('guarded', *sys.argv[1:])\n")
        return subprocess.run(["sh", "-c", entry], cwd=repo, capture_output=True, text=True)

    def test_a_missing_guard_fails_the_push_in_a_loop_repo_and_stays_quiet_elsewhere(self) -> None:
        hooks = self._hooks(include_agent_layer=True)
        for name in ("push_merge_guard", "hold_guard"):
            entry = hooks[name]["entry"]
            with self.subTest(name, policy=True, guard=False):  # #246: a guard that exits 0 unseen guards nothing
                done = self._push(entry, policy=True, guard=False)
                self.assertEqual(1, done.returncode, done.stdout + done.stderr)
                self.assertIn(f"{name} found no", done.stderr)
                self.assertIn("mise run agent:sync", done.stderr)
            with self.subTest(name, policy=False, guard=False):
                done = self._push(entry, policy=False, guard=False)
                self.assertEqual((0, "", ""), (done.returncode, done.stdout, done.stderr))
            for guard_dir in (".agents/skills/guards/scripts", ".claude/skills/guards/scripts"):
                for policy in (True, False):
                    with self.subTest(name, policy=policy, guard=True, guard_dir=guard_dir):
                        done = self._push(entry, policy=policy, guard=True, guard_dir=guard_dir)
                        self.assertEqual((0, "guarded --git-pre-push\n"), (done.returncode, done.stdout), done.stderr)

    def test_without_agent_layer_no_push_guards(self) -> None:
        hooks = self._hooks(include_agent_layer=False)
        self.assertNotIn("push_merge_guard", hooks)
        self.assertNotIn("hold_guard", hooks)
        self.assertIn("test:changed", hooks)

    def test_with_the_loop_off_no_push_guards_and_no_gatekeeper_text(self) -> None:
        # the guards are the gatekeeper's: a project without the loop has neither them nor a line naming them
        for answers in ({"include_agent_layer": True}, {"include_agent_layer": False}):
            with self.subTest(**answers):
                project = render(loop=False, **answers)
                text = (project / ".pre-commit-config.yaml").read_text()
                hooks = {hook["id"] for repo in yaml.safe_load(text)["repos"] for hook in repo["hooks"]}
                self.assertFalse({"push_merge_guard", "hold_guard"} & hooks)
                self.assertNotIn("gatekeeper", text.lower())
                self.assertIn("test:changed", hooks)


if __name__ == "__main__":
    unittest.main()
