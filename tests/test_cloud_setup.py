"""This repo's cloud setup script (.agents/scripts/cloud-setup.sh) with fake mise and curl: uv that mise installs lands in
mise's shims directory, so the pyyaml pre-warm only finds it when the script's PATH names that directory."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / ".agents/scripts/cloud-setup.sh"
FAKE_MISE = """#!/bin/sh
# `mise use -g uv@latest` drops a uv shim; every other call (exec apm) succeeds
if [ "$1" = use ]; then
  mkdir -p "$HOME/.local/share/mise/shims" && printf '#!/bin/sh\\nexit 0\\n' > "$HOME/.local/share/mise/shims/uv"
  chmod +x "$HOME/.local/share/mise/shims/uv"
fi
exit 0
"""


class CloudSetupTest(unittest.TestCase):
    def test_uv_installed_by_mise_is_found_by_the_pyyaml_step(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home, fakes, log = Path(tmp, "home"), Path(tmp, "bin"), Path(tmp, "setup.log")
            fakes.mkdir()
            home.mkdir()
            (fakes / "mise").write_text(FAKE_MISE)
            (fakes / "mise").chmod(0o755)
            env = {"HOME": str(home), "PATH": f"{fakes}:/usr/bin:/bin", "CLOUD_SETUP_LOG": str(log)}
            done = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
            self.assertEqual(0, done.returncode, done.stderr)
            text = log.read_text()
            self.assertNotIn("FAILED", text)
            self.assertIn("pyyaml: ", text)


if __name__ == "__main__":
    unittest.main()
