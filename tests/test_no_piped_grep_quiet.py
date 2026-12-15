"""No workflow or shell template pipes into a grep that may exit early (ShellCheck SC2337).

GitHub Actions runs `run:` blocks under `bash -eo pipefail`. `grep -q`, `-m` and `-L` can exit
before the producer finishes writing, so the producer dies of SIGPIPE and `pipefail` turns a match
into a failure. Feed grep with process substitution (`grep -q pat < <(cmd)`) instead.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIPED_EARLY_EXIT_GREP = re.compile(
    r"\|\s*grep\b[^|\n]*?\s(-[A-Za-z]*[qmL][A-Za-z]*|--quiet|--silent|--max-count\b|--files-without-match)"
)
SUFFIXES = {".yml", ".yaml", ".jinja", ".sh"}


class NoPipedGrepQuietTest(unittest.TestCase):
    def test_no_piped_early_exit_grep(self):
        offenders = []
        for base in (ROOT / ".github", ROOT / "templates"):
            for path in base.rglob("*"):
                if not path.is_file() or not SUFFIXES & set(path.suffixes):
                    continue
                for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                    if PIPED_EARLY_EXIT_GREP.search(line):
                        offenders.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
        self.assertEqual(offenders, [], "use `grep -q pat < <(cmd)` instead of `cmd | grep -q pat`")


if __name__ == "__main__":
    unittest.main()
