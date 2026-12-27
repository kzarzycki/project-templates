"""This repo's cloud setup script (.agents/scripts/cloud-setup.sh) with a fake mise: uv that mise installs lands in
mise's shims directory, so the later steps only find it when the script's PATH names that directory."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".agents/scripts/cloud-setup.sh"
TEMPLATE_SCRIPT = ROOT / "templates/_base/_claude_cloud_setup.sh"
# `uv tool install <name>==<version>` drops the tool in ~/.local/bin, one package per call as the real uv takes them
FAKE_UV = """#!/bin/sh
[ "$1 $2" = "tool install" ] || exit 0
[ -z "${UV_FAILS:-}" ] || exit 42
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
FAKE_ID = """#!/bin/sh
if [ "${1:-}" = "-u" ]; then
  printf '%s\n' "${FAKE_UID:-1000}"
  exit 0
fi
exit 1
"""
FAKE_DPKG = """#!/bin/sh
if [ "${1:-}" = "-s" ] && [ -n "${2:-}" ]; then
  status_file="$FAKE_DPKG_DIR/$2"
  if [ -f "$status_file" ]; then
    exec cat "$status_file"
  fi
  printf "dpkg-query: package '%s' is not installed and no information is available\n" "$2" >&2
  exit 1
fi
exit 2
"""
FAKE_APT_GET = """#!/bin/sh
{
  printf '%s\n' "---CALL---"
  printf '%s\n' "$@"
} >> "$APT_LOG"
exit 0
"""
FAKE_SUDO = """#!/bin/sh
{
  printf '%s\n' "---CALL---"
  printf '%s\n' "$@"
} >> "$SUDO_LOG"
if [ "${1:-}" = "-n" ] && [ "${2:-}" = "true" ]; then
  exit "${FAKE_SUDO_RC:-0}"
fi
exit 0
"""


def _parse_argv_log(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    calls: list[list[str]] = []
    for line in path.read_text().splitlines():
        if line == "---CALL---":
            calls.append([])
        elif calls:
            calls[-1].append(line)
    return calls


class CloudSetupTest(unittest.TestCase):
    def set_up_cloud(self, **env: str) -> tuple[str, str]:
        """The setup log and what uv installed."""
        with tempfile.TemporaryDirectory() as tmp:
            home, fakes, log = Path(tmp, "home"), Path(tmp, "bin"), Path(tmp, "setup.log")
            fakes.mkdir()
            home.mkdir()
            (fakes / "mise").write_text(FAKE_MISE)
            (fakes / "mise").chmod(0o755)
            (fakes / "uv-shim").write_text(FAKE_UV)
            (fakes / "uv-shim").chmod(0o755)
            env = {"HOME": str(home), "PATH": f"{fakes}:/usr/bin:/bin", "CLOUD_SETUP_LOG": str(log),
                   "FAKE_UV": str(fakes / "uv-shim"), **env}
            done = subprocess.run(["bash", str(SCRIPT)], check=False, env=env, capture_output=True, text=True)
            self.assertEqual(0, done.returncode, done.stderr)
            installed = home / "installed"
            return log.read_text(), installed.read_text() if installed.exists() else ""

    def test_uv_installed_by_mise_installs_the_tools_ci_pins(self) -> None:
        text, installed = self.set_up_cloud()
        self.assertNotIn("FAILED", text)
        self.assertIn("pyyaml: ", text)
        pins = re.findall(r"uv tool install (\S+==\S+)", (ROOT / ".github/workflows/ci.yml").read_text())
        self.assertEqual(sorted(set(pins)), sorted(installed.split()))
        proof = json.loads((ROOT / ".claude/claude-cloud-environment.json").read_text())["proof"]
        for pin in set(pins):
            self.assertIn(f"{pin.split('==')[0]} --version", str(proof))

    def test_a_failed_install_is_logged_and_setup_still_comes_up(self) -> None:
        text, _ = self.set_up_cloud(UV_FAILS="1")
        for tool in ("copier", "pre-commit"):
            self.assertIn(f"FAILED: {tool}", text)
            self.assertIn(f"FAILED, missing: {tool}", text)


class TemplatedCloudSetupAptTest(unittest.TestCase):
    def _run_template_setup(
        self,
        *,
        pkg_statuses: dict[str, str],
        pkg_descriptions: dict[str, str] | None = None,
        apt_packages: str = "",
        uid: int = 1000,
        sudo_rc: int | None = 1,
        extra_script: str | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]], list[list[str]]]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            fakes = root / "bin"
            dpkg_dir = root / "dpkg"
            apt_log = root / "apt.log"
            sudo_log = root / "sudo.log"
            home.mkdir()
            fakes.mkdir()
            dpkg_dir.mkdir()

            for tool in ("grep", "cat"):
                real = shutil.which(tool)
                self.assertIsNotNone(real, f"{tool} not found on host")
                assert real is not None
                (fakes / tool).symlink_to(real)

            for name, body in (
                ("mise", "#!/bin/sh\nexit 0\n"),
                ("id", FAKE_ID),
                ("dpkg", FAKE_DPKG),
                ("apt-get", FAKE_APT_GET),
            ):
                p = fakes / name
                p.write_text(body)
                p.chmod(0o755)

            if sudo_rc is not None:
                p = fakes / "sudo"
                p.write_text(FAKE_SUDO)
                p.chmod(0o755)

            descriptions = pkg_descriptions or {}
            for pkg, status in pkg_statuses.items():
                body = f"Package: {pkg}\nStatus: {status}\n"
                if pkg in descriptions:
                    body += f"Description: {descriptions[pkg]}\n"
                (dpkg_dir / pkg).write_text(body)

            script_path = TEMPLATE_SCRIPT
            if extra_script is not None:
                script_path = root / "cloud-setup.sh"
                base_text = TEMPLATE_SCRIPT.read_text()
                script_path.write_text(base_text.replace("exit 0\n", f"{extra_script}\nexit 0\n"))

            env = {
                "HOME": str(home),
                "PATH": str(fakes),
                "FAKE_UID": str(uid),
                "FAKE_DPKG_DIR": str(dpkg_dir),
                "APT_LOG": str(apt_log),
                "SUDO_LOG": str(sudo_log),
            }
            if sudo_rc is not None:
                env["FAKE_SUDO_RC"] = str(sudo_rc)
            if apt_packages:
                env["CLOUD_SETUP_APT_PACKAGES"] = apt_packages

            bash = shutil.which("bash")
            assert bash is not None
            done = subprocess.run([bash, str(script_path)], check=False, env=env, capture_output=True, text=True)
            return done, _parse_argv_log(apt_log), _parse_argv_log(sudo_log)

    def test_installed_and_held_packages_are_skipped_in_non_root_mode(self) -> None:
        done, apt_calls, sudo_calls = self._run_template_setup(
            pkg_statuses={
                "pkg-installed": "install ok installed",
                "pkg-held": "hold ok installed",
            },
            apt_packages="pkg-installed pkg-held",
            uid=1000,
            sudo_rc=1,
        )
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual([], apt_calls)
        self.assertEqual([], sudo_calls)

    def test_installed_and_held_packages_are_skipped_in_privileged_modes(self) -> None:
        for uid, sudo_rc in ((0, None), (1000, 0)):
            with self.subTest(uid=uid, sudo_rc=sudo_rc):
                done, apt_calls, sudo_calls = self._run_template_setup(
                    pkg_statuses={
                        "pkg-installed": "install ok installed",
                        "pkg-held": "hold ok installed",
                    },
                    apt_packages="pkg-installed pkg-held",
                    uid=uid,
                    sudo_rc=sudo_rc,
                )
                self.assertEqual(0, done.returncode, done.stderr)
                self.assertEqual([], apt_calls)
                self.assertEqual([], sudo_calls)

    def test_residual_config_and_missing_packages_fail_non_root_with_exact_names(self) -> None:
        for sudo_rc in (1, None):
            with self.subTest(sudo_rc=sudo_rc):
                done, apt_calls, sudo_calls = self._run_template_setup(
                    pkg_statuses={
                        "pkg-installed": "install ok installed",
                        "pkg-held": "hold ok installed",
                        "pkg-residual": "deinstall ok config-files",
                        "pkg-unknown": "unknown ok not-installed",
                    },
                    apt_packages="pkg-installed pkg-held pkg-residual pkg-unknown pkg-missing",
                    uid=1000,
                    sudo_rc=sudo_rc,
                )
                self.assertNotEqual(0, done.returncode)
                self.assertEqual([], apt_calls)
                if sudo_rc is None:
                    self.assertEqual([], sudo_calls)
                else:
                    self.assertEqual([["-n", "true"]], sudo_calls)
                err_lines = [line for line in done.stderr.splitlines() if line.startswith("ERROR:")]
                self.assertEqual(
                    [
                        "ERROR: missing required apt packages (no root or passwordless sudo): "
                        "pkg-residual pkg-unknown pkg-missing"
                    ],
                    err_lines,
                    done.stderr,
                )

    def test_multiline_cloud_setup_apt_packages_checks_all_lines(self) -> None:
        done, apt_calls, sudo_calls = self._run_template_setup(
            pkg_statuses={"installed-mid": "install ok installed"},
            apt_packages="missing-first\ninstalled-mid\nmissing-last",
            uid=1000,
            sudo_rc=1,
        )
        self.assertNotEqual(0, done.returncode)
        self.assertEqual([], apt_calls)
        self.assertEqual([["-n", "true"]], sudo_calls)
        err_lines = [line for line in done.stderr.splitlines() if line.startswith("ERROR:")]
        self.assertEqual(
            [
                "ERROR: missing required apt packages (no root or passwordless sudo): "
                "missing-first missing-last"
            ],
            err_lines,
            done.stderr,
        )

    def test_crlf_cloud_setup_apt_packages_strips_carriage_returns(self) -> None:
        done, apt_calls, sudo_calls = self._run_template_setup(
            pkg_statuses={
                "installed-a": "install ok installed",
                "installed-b": "install ok installed",
            },
            apt_packages="installed-a\r\ninstalled-b",
            uid=1000,
            sudo_rc=1,
        )
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual([], apt_calls)
        self.assertEqual([], sudo_calls)

        done, apt_calls, sudo_calls = self._run_template_setup(
            pkg_statuses={"installed-a": "install ok installed"},
            apt_packages="installed-a\r\nmissing-b",
            uid=1000,
            sudo_rc=1,
        )
        self.assertNotEqual(0, done.returncode)
        self.assertEqual([], apt_calls)
        self.assertEqual([["-n", "true"]], sudo_calls)
        err_lines = [line for line in done.stderr.splitlines() if line.startswith("ERROR:")]
        self.assertEqual(
            ["ERROR: missing required apt packages (no root or passwordless sudo): missing-b"],
            err_lines,
            done.stderr,
        )

    def test_large_dpkg_output_does_not_sigpipe_under_pipefail(self) -> None:
        large_desc = ("long package description line " * 100 + "\n") * 64  # >190 KB (> OS pipe buffer)
        done, apt_calls, sudo_calls = self._run_template_setup(
            pkg_statuses={"pkg-big": "install ok installed"},
            pkg_descriptions={"pkg-big": large_desc},
            uid=1000,
            sudo_rc=1,
            extra_script=(
                "set -euo pipefail\n"
                "apt_pkg_installed pkg-big || exit $?\n"
                "ensure_apt_packages pkg-big || exit $?"
            ),
        )
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual([], apt_calls)
        self.assertEqual([], sudo_calls)

    def test_residual_config_triggers_install_with_sudo(self) -> None:
        done, apt_calls, sudo_calls = self._run_template_setup(
            pkg_statuses={
                "pkg-installed": "install ok installed",
                "pkg-held": "hold ok installed",
                "pkg-residual": "deinstall ok config-files",
            },
            apt_packages="pkg-installed pkg-held pkg-residual pkg-absent",
            uid=1000,
            sudo_rc=0,
        )
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual([], apt_calls)
        self.assertEqual(
            [
                ["-n", "true"],
                ["-n", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "update", "-qq"],
                [
                    "-n",
                    "env",
                    "DEBIAN_FRONTEND=noninteractive",
                    "apt-get",
                    "install",
                    "-y",
                    "--no-install-recommends",
                    "pkg-residual",
                    "pkg-absent",
                ],
            ],
            sudo_calls,
        )

    def test_sudo_skips_satisfied_groups_and_updates_apt_once(self) -> None:
        done, apt_calls, sudo_calls = self._run_template_setup(
            pkg_statuses={
                "pkg-a": "install ok installed",
                "pkg-b": "hold ok installed",
                "pkg-c": "deinstall ok config-files",
            },
            uid=1000,
            sudo_rc=0,
            extra_script=(
                "ensure_apt_packages pkg-a pkg-b || exit $?\n"
                "ensure_apt_packages pkg-a pkg-c || exit $?\n"
                "ensure_apt_packages pkg-d || exit $?"
            ),
        )
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual([], apt_calls)
        self.assertEqual(
            [
                ["-n", "true"],
                ["-n", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "update", "-qq"],
                [
                    "-n",
                    "env",
                    "DEBIAN_FRONTEND=noninteractive",
                    "apt-get",
                    "install",
                    "-y",
                    "--no-install-recommends",
                    "pkg-c",
                ],
                ["-n", "true"],
                [
                    "-n",
                    "env",
                    "DEBIAN_FRONTEND=noninteractive",
                    "apt-get",
                    "install",
                    "-y",
                    "--no-install-recommends",
                    "pkg-d",
                ],
            ],
            sudo_calls,
        )

    def test_root_skips_satisfied_groups_and_updates_apt_once(self) -> None:
        done, apt_calls, sudo_calls = self._run_template_setup(
            pkg_statuses={
                "pkg-a": "install ok installed",
                "pkg-b": "hold ok installed",
                "pkg-c": "deinstall ok config-files",
            },
            uid=0,
            sudo_rc=0,
            extra_script=(
                "ensure_apt_packages pkg-a pkg-b || exit $?\n"
                "ensure_apt_packages pkg-a pkg-c || exit $?\n"
                "ensure_apt_packages pkg-d || exit $?"
            ),
        )
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual([], sudo_calls)
        self.assertEqual(
            [
                ["update", "-qq"],
                ["install", "-y", "--no-install-recommends", "pkg-c"],
                ["install", "-y", "--no-install-recommends", "pkg-d"],
            ],
            apt_calls,
        )


if __name__ == "__main__":
    unittest.main()
