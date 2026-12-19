from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_agent_layer_generation import render
from tests.test_agent_mise_tasks import MISE, fake_executable

BEGIN = "# >>> pack-declared ignore lines (written by agent:sync) >>>"


class PackDeclaredLinesTest(unittest.TestCase):
    """A pack declares its ignore lines and mise tasks in files inside its skill folder; the template carries no copy."""

    def setUp(self) -> None:
        cls = self
        cls.project = render(include_mise=True, include_agent_layer=True, include_fnox=False)
        subprocess.run(["git", "init", "-q"], cwd=cls.project, check=True)
        cls.bin = Path(tempfile.mkdtemp(prefix="pack-lines-bin-"))
        for name in ("apm", "claude", "codex"):
            fake_executable(cls.bin, name)
        (cls.bin / "mise").symlink_to(MISE)
        uv = cls.bin / "uv"
        uv.write_text('#!/bin/sh\n[ "$1" = run ] || exit 2\nshift\nexec python3 "$@"\n')
        uv.chmod(0o755)
        cls.env = os.environ.copy()
        cls.env.update(
            {
                "COMMAND_LOG": str(cls.bin / "commands.log"),
                "MISE_CACHE_DIR": str(cls.bin / "mise-cache"),
                "MISE_DATA_DIR": str(cls.bin / "mise-data"),
                "MISE_OFFLINE": "true",
                "MISE_STATE_DIR": str(cls.bin / "mise-state"),
                "MISE_TRUSTED_CONFIG_PATHS": str(cls.project),
                "PATH": f"{cls.bin}:/usr/bin:/bin",
            }
        )
        cls.pack = cls.project / ".agents" / "skills" / "fake-pack"
        cls.pack.mkdir(parents=True)
        (cls.pack / "gitignore.lines").write_text("# fake-pack deployed output\n.fake-pack-deploy/\n")
        (cls.pack / "mise-tasks.toml").write_text(
            '["fake:hello"]\ndescription = "Says hello from a pack."\nrun = "echo hello"\n'
        )

    def mise(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [MISE, *arguments], cwd=self.project, env=self.env, capture_output=True, text=True
        )

    def ignored(self, path: str) -> bool:
        return subprocess.run(["git", "check-ignore", "-q", path], cwd=self.project).returncode == 0

    def sync(self) -> None:
        result = self.mise("run", "--skip-tools", "agent:sync")
        self.assertEqual(0, result.returncode, result.stderr)

    def test_gitignore_lines_a_pack_ships_are_ignored(self) -> None:
        self.assertFalse(self.ignored(".fake-pack-deploy/file"))
        self.sync()
        self.assertTrue(self.ignored(".fake-pack-deploy/file"))
        self.assertTrue(self.ignored(".env"), "the template's own lines stay")

    def test_mise_lists_a_task_a_pack_ships(self) -> None:
        result = self.mise("tasks", "ls")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("fake:hello", result.stdout)

    def test_block_rewrite_twice_leaves_gitignore_unchanged(self) -> None:
        self.sync()
        first = (self.project / ".gitignore").read_text()
        self.assertEqual(1, first.count(BEGIN))
        self.sync()
        self.assertEqual(first, (self.project / ".gitignore").read_text())

    def test_pack_shipping_neither_file_changes_nothing(self) -> None:
        project = render(include_mise=True, include_agent_layer=True, include_fnox=False)
        before = (project / ".gitignore").read_text()
        env = dict(self.env, MISE_TRUSTED_CONFIG_PATHS=str(project))
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        (project / ".agents" / "skills" / "bare-pack").mkdir(parents=True)
        result = subprocess.run(
            [MISE, "run", "--skip-tools", "agent:sync"], cwd=project, env=env, capture_output=True, text=True
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(before, (project / ".gitignore").read_text())


if __name__ == "__main__":
    unittest.main()
