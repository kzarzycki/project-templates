"""The commented `land.head_proof` example with the stack's end-to-end `test_paths` (kzarzycki/agent-skills#5306).

No template ships an end-to-end tier, and an active `head_proof` holds every PR until its status is posted, so the seed
only offers the block: the app/UI types render it commented, the others render nothing. The tests uncomment it and give it
to the first pack that knows `test_paths`, which is newer than the template's floor.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.test_agent_layer_generation import LEAVES, render

E2E_PACK_REF = "engineering-v0.37.186-dev"  # the first release that reads `head_proof.test_paths`
# Each type's globs, a path they must take as an end-to-end test, and the starter's own unit test, which they must not.
E2E = {
    "apple/xcode": (["**/*UITests/**"], ["AppUITests/LoginUITests.swift", "App/AppUITests/LoginUITests.swift"],
                    ["Tests/demo_tests/GreetingTests.swift", "Sources/demo/Greeting.swift"]),
    "software/java": (["**/src/androidTest/**"], ["src/androidTest/java/LoginTest.java", "app/src/androidTest/java/LoginTest.java"],
                      ["src/test/java/com/example/demo/AppTest.java", "src/main/java/com/example/demo/App.java"]),
    "software/node": (["tests/e2e/**", "e2e/**", "playwright/**"], ["tests/e2e/login.spec.ts", "e2e/login.spec.ts", "playwright/login.spec.ts"],
                      ["tests/smoke.test.ts", "src/index.ts"]),
}
JUDGE = (
    "import json, sys; sys.path.insert(0, sys.argv[1]); import gatekeeper as g\n"
    "proof = g.head_proof(open(sys.argv[2]).read())\n"
    "print(json.dumps([proof, {p: g.under(p, proof['test_paths']) for p in sys.argv[3:]}]))"
)
_PACK: list[Path] = []


def e2e_pack() -> Path:
    """The agent-skills repo at E2E_PACK_REF, fetched once per run; the test is skipped without network."""
    if not _PACK:
        checkout = Path(tempfile.mkdtemp(prefix="e2e-pack-"))
        atexit.register(shutil.rmtree, checkout, True)
        fetched = subprocess.run(
            ["git", "clone", "-q", "--depth", "1", "--branch", E2E_PACK_REF, "https://github.com/kzarzycki/agent-skills",
             str(checkout / "pack")],
            capture_output=True, text=True,
        )
        if fetched.returncode:
            raise unittest.SkipTest(f"cannot fetch {E2E_PACK_REF}: {fetched.stderr.strip()}")
        _PACK.append(checkout / "pack")
    return _PACK[0]


def uncommented(text: str) -> str:
    """The seed as a person turns the block on: its four lines, each without the `# `."""
    return re.sub(r"(?m)^  # (head_proof:|  (?:status|env|test_paths): .*)$", r"  \1", text)


class HeadProofPathsTest(unittest.TestCase):
    def check(self, project_type: str, answers: dict, queue: bool = False) -> None:
        """The seed asks no head proof as rendered; an app type's commented block holds the stack's globs."""
        text = (render(project_type, **answers, merge_queue=queue) / ".gatekeeper.yml").read_text()
        self.assertNotIn("head_proof", yaml.safe_load(text)["land"] or {})
        if project_type not in E2E:
            self.assertNotIn("head_proof", text)
            return
        self.assertIn(E2E_PACK_REF, text)
        proof = {"status": "gate-e2e", "env": ["GATE_E2E_TESTS"], "test_paths": E2E[project_type][0]}
        self.assertEqual({**({"queue": "github"} if queue else {}), "head_proof": proof},
                         yaml.safe_load(uncommented(text))["land"])

    def test_the_node_seed_offers_a_head_proof(self) -> None:  # one type each, fast enough for a PR's CI
        self.check("software/node", {})

    def test_the_python_seed_offers_none(self) -> None:
        self.check("software/python", {})

    def test_no_seed_asks_a_head_proof_and_only_app_types_offer_one(self) -> None:
        for project_type, answers in LEAVES:
            for queue in (False, True):
                with self.subTest(project_type=project_type, queue=queue, **answers):
                    self.check(project_type, answers, queue)

    def test_the_uncommented_block_passes_the_packs_checks_and_matches_only_end_to_end_tests(self) -> None:
        pack = e2e_pack()
        for project_type, (globs, tests, others) in E2E.items():
            with self.subTest(project_type=project_type):
                project = render(project_type)
                policy = project / ".gatekeeper.yml"
                policy.write_text(uncommented(policy.read_text()))
                with tempfile.TemporaryDirectory() as home:
                    checked = subprocess.run(  # what lint:loop-config runs
                        ["uv", "run", "-q", "--script", str(pack / "omnigent/skills/omnigent-agents/scripts/loop_config.py"),
                         "check", "--repo", str(project)],
                        capture_output=True, text=True, env={**os.environ, "HOME": home},
                    )
                self.assertEqual(0, checked.returncode, checked.stdout + checked.stderr)
                judged = subprocess.run(
                    ["uv", "run", "-q", "--with", "PyYAML==6.0.3", "python", "-c", JUDGE,
                     str(pack / "gatekeeper/skills/gatekeeper/scripts"), str(policy), *tests, *others],
                    capture_output=True, text=True,
                )
                self.assertEqual(0, judged.returncode, judged.stdout + judged.stderr)
                proof, taken = json.loads(judged.stdout)
                self.assertEqual(globs, proof["test_paths"])
                self.assertEqual({**dict.fromkeys(tests, True), **dict.fromkeys(others, False)}, taken)


if __name__ == "__main__":
    unittest.main()
