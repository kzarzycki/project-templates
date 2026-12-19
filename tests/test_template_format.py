"""The template's own Python files are ruff-format stable (#353): a generated project's `lint:ruff-format` rewrites
what isn't, so its `check:lint` fails there and only the slow tier would notice. The check reads the config file the
project receives and the Python target copier.yml defaults to, so the line length and target have one source."""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "templates/_lang/python/_ruff_base.toml"
# the ruff a freshly generated project resolves (pyproject: ruff>=0.15.22)
RUFF = ["uv", "run", "-q", "--no-project", "--with", "ruff>=0.15.22", "ruff"]


def template_python_files() -> list[str]:
    """The plain .py files under templates/ (symlinked copies count once): what a project receives unrendered."""
    return sorted({str(path.resolve()) for path in (ROOT / "templates").rglob("*.py")})


class TemplateFormatTest(unittest.TestCase):
    def test_the_template_python_files_are_ruff_format_stable_under_the_projects_config(self) -> None:
        files = template_python_files()
        self.assertTrue(files)
        version = re.search(r'^python_version:\n(?:  .*\n)*?  default: "(\d+)\.(\d+)"', (ROOT / "copier.yml").read_text(), re.M)
        self.assertTrue(version, "copier.yml has no python_version default")
        target = "py" + "".join(version.groups())
        done = subprocess.run([*RUFF, "format", "--check", "--diff", "--config", str(CONFIG), "--target-version", target, *files],
                              capture_output=True, text=True, check=False)
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
