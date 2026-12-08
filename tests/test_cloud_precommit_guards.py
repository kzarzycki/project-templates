from __future__ import annotations

import unittest

import yaml

from tests.test_agent_layer_generation import mise_config, render

HOOK_TYPES = "-t pre-commit -t commit-msg -t pre-push"


class CloudPrecommitGuardsTest(unittest.TestCase):
    def test_cloud_setup_installs_all_hook_types_and_a_template_dir(self) -> None:
        project = render(include_agent_layer=True)
        script = (project / ".claude" / "claude-cloud-setup.sh").read_text()
        self.assertIn('git config --global init.templateDir "$HOME/.git-template"', script)
        self.assertIn(f'mise exec -- pre-commit init-templatedir "$HOME/.git-template" {HOOK_TYPES}', script)
        self.assertIn(f"mise exec -- pre-commit install {HOOK_TYPES}", script)
        self.assertLess(script.index("mise install"), script.index("init.templateDir"))

    def test_setup_dev_installs_all_hook_types(self) -> None:
        task = mise_config(render())["tasks"]["setup:dev"]
        self.assertIn(f"pre-commit install --allow-missing-config --install-hooks {HOOK_TYPES}", task["run"])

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
            self.assertIn(f".claude/hooks/engineering-hooks/hooks/{name}.py", hook["entry"])
            self.assertIn("--git-pre-push", hook["entry"])
            self.assertIn("unset $(git rev-parse --local-env-vars)", hook["entry"])
            self.assertIn("|| exit 0", hook["entry"])

    def test_without_agent_layer_no_push_guards(self) -> None:
        hooks = self._hooks(include_agent_layer=False)
        self.assertNotIn("push_merge_guard", hooks)
        self.assertNotIn("hold_guard", hooks)
        self.assertIn("test:changed", hooks)


if __name__ == "__main__":
    unittest.main()
