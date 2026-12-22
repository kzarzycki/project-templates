"""This repo's cloud setup script (.agents/scripts/cloud-setup.sh) with a fake mise: uv that mise installs lands in
mise's shims directory, so the later steps only find it when the script's PATH names that directory."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".agents/scripts/cloud-setup.sh"
# `uv tool install <name>==<version>` drops the tool in ~/.local/bin, one package per call as the real uv takes them
FAKE_UV = """#!/bin/sh
[ "$1 $2" = "tool install" ] || exit 0
[ $# -eq 3 ] || exit 2
echo "$3" >> "$HOME/installed"
mkdir -p "$HOME/.local/bin" && touch "$HOME/.local/bin/${3%%==*}" && chmod +x "$HOME/.local/bin/${3%%==*}"
"""
FAKE_MISE = """#!/bin/sh
# `mise use -g uv@latest` drops a uv shim; every other call (exec apm) succeeds
if [ "$1" = use ]; then
  mkdir -p "$HOME/.local/share/mise/shims" && cp "$FAKE_UV" "$HOME/.local/share/mise/shims/uv"
  chmod +x "$HOME/.local/share/mise/shims/uv"
fi
exit 0
"""


class CloudSetupTest(unittest.TestCase):
    def test_uv_installed_by_mise_installs_the_tools_ci_pins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, fakes, log = Path(tmp, "home"), Path(tmp, "bin"), Path(tmp, "setup.log")
            fakes.mkdir()
            home.mkdir()
            (fakes / "mise").write_text(FAKE_MISE)
            (fakes / "mise").chmod(0o755)
            (fakes / "uv-shim").write_text(FAKE_UV)
            (fakes / "uv-shim").chmod(0o755)
            env = {"HOME": str(home), "PATH": f"{fakes}:/usr/bin:/bin", "CLOUD_SETUP_LOG": str(log),
                   "FAKE_UV": str(fakes / "uv-shim")}
            done = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
            self.assertEqual(0, done.returncode, done.stderr)
            text = log.read_text()
            self.assertNotIn("FAILED", text)
            self.assertIn("pyyaml: ", text)
            pins = re.findall(r"uv tool install (\S+==\S+)", (ROOT / ".github/workflows/ci.yml").read_text())
            self.assertEqual(sorted(set(pins)), sorted((home / "installed").read_text().split()))


if __name__ == "__main__":
    unittest.main()
