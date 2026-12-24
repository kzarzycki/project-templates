from __future__ import annotations

import functools
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import affected_tests as at  # noqa: E402

ALL = at.all_modules()
RENDERS = sorted(at.RENDERS)
# Copies a template it writes itself, never this repo's: no template path covers it.
OWN_TEMPLATE = {"tests.test_next_tag", "tests.test_new_sh"}


def modules(changed: list[str]) -> list[str]:
    return at.affected(changed)[0]


def modules_of(names: list[str]) -> list[str]:
    return sorted({".".join(name.split(".")[:2]) for name in names})


@functools.cache
def every_test_id() -> frozenset[str]:
    return frozenset(f"{module}.{cls}.{name}" for module in ALL for cls, names in at.test_names(module).items() for name in names)


def expand(names: list[str]) -> set[str]:
    """The single tests a selector output runs."""
    return {test for test in every_test_id() for name in names if test == name or test.startswith(name + ".")}


class SelectTests(unittest.TestCase):
    def test_docs_only_runs_the_version_contract(self):
        self.assertEqual(modules(["docs/knowledge/gotchas.md", ".gitignore", ".gatekeeper.yml"]), ["tests.test_version_contract"])

    def test_readme_and_examples_run_the_tests_that_read_them(self):
        self.assertEqual(modules(["README.md"]), sorted(dict(at.PATHS)["README.md"]))
        self.assertEqual(modules(["examples/agent-layer-mvp/apm.yml"]),
                         ["tests.test_agent_layer_generation", "tests.test_version_contract", "tests.test_workflow_policy"])

    def test_one_test_file_runs_itself(self):
        self.assertEqual(modules(["tests/test_gate_slot.py"]), ["tests.test_gate_slot"])

    def test_a_shared_helper_module_runs_every_module_importing_it(self):
        # test_compiled_update imports test_adopt_merge, which imports test_loop_switch: a change reaches it
        for helper in ("tests/test_agent_layer_generation.py", "tests/test_loop_switch.py", "tests/test_adopt_merge.py",
                       "tests/test_workflow_policy.py"):
            with self.subTest(helper=helper):
                selected = modules([helper])
                self.assertIn("tests.test_compiled_update" if "workflow" not in helper else "tests.test_promote", selected)
        self.assertEqual(sorted(set(ALL) - set(modules(["tests/test_agent_layer_generation.py"]))),
                         ["tests.test_affected_tests", "tests.test_bootstrap_local_source", "tests.test_ci_check", "tests.test_cloud_setup", "tests.test_diff_cover_reformat",
                          "tests.test_python_selector",
                          "tests.test_template_format", "tests.test_testmon_data", "tests.test_version_contract"])

    def test_every_import_of_a_test_module_is_followed(self):
        for module in ALL:
            source = at._source(module).read_text()
            for imported in re.findall(r"^from (tests\.test_\w+) import", source, re.MULTILINE):
                with self.subTest(module=module, imports=imported):
                    self.assertIn(module, at.importers(imported))

    def test_a_workflow_other_than_ci_runs_the_tests_that_read_workflows(self):
        self.assertEqual(modules([".github/workflows/promote.yml"]),
                         ["tests.test_promote", "tests.test_version_contract", "tests.test_workflow_policy"])

    def test_wide_paths_run_every_module(self):
        for path in (".github/workflows/ci.yml", "tests/conftest.py", "tests/fixtures/engineering/x", "scripts/affected_tests.py",
                     "copier.yml", "something/unknown.txt", "scripts/new_script.py", "Makefile"):
            self.assertEqual(modules([path]), ALL, path)

    def test_a_shared_template_part_runs_every_module_that_renders(self):
        for path in ("templates/_base/_gate_slot.sh", "templates/_lang/python/_pyproject.toml.jinja",
                     "templates/_loop/scripts/affected_tests.py", "templates/new_folder/x"):
            self.assertEqual(modules([path]), RENDERS, path)
        self.assertNotIn("tests.test_promote", RENDERS)

    def test_a_template_python_file_runs_the_format_check(self):
        for path in ("templates/_loop/scripts/affected_tests.py", "templates/_lang/python/_testmon_data.py",
                     "templates/software/python/tests/test_smoke.py.jinja"):
            with self.subTest(path=path):
                self.assertIn("tests.test_template_format", modules([path]))

    def test_a_template_types_file_runs_the_modules_that_render_that_type(self):
        java = modules(["templates/software/java/build.gradle.kts.jinja"])
        self.assertEqual(java, sorted({*at.EVERY_TYPE, *at.BY_TYPE["software/java"]}))
        python = modules(["templates/software/python/AGENTS.md.jinja"])
        self.assertEqual(python, sorted({*at.EVERY_TYPE, *at.BY_TYPE["software/python"]}))
        self.assertIn("tests.test_seeds", python)
        self.assertNotIn("tests.test_seeds", java)
        self.assertNotIn("tests.test_agent_mise_tasks", java)
        # a path under a type's own folder matches it, not a sibling whose name it starts with
        self.assertEqual(modules(["templates/ai/mcp/x"]), sorted({*at.EVERY_TYPE, *at.BY_TYPE["ai/mcp"]}))

    def test_the_map_names_every_type_copier_offers_and_only_real_modules(self):
        copier = (at.ROOT / "copier.yml").read_text()
        offered = set(re.findall(r"^    [^:\n]+:\s+([a-z]+/[a-z]+)$", copier, re.MULTILINE))
        self.assertEqual(offered, set(at.BY_TYPE))
        for project_type in at.BY_TYPE:
            self.assertTrue((at.ROOT / "templates" / project_type).is_dir(), project_type)
        for prefix, modules in at.PATHS:
            for module in modules:
                with self.subTest(prefix=prefix, module=module):
                    self.assertTrue(module == "*" or module in ALL)

    def test_a_module_that_renders_a_type_is_mapped_to_it(self):
        # The map is written by hand, so a test that starts rendering a type fails here until the map says so.
        renders = re.compile(r"\brender\(|\bcopier\(|\"copier\", *\"(copy|update)\"|generate_project\(|template_repo\(|template_from_tag\(")
        for module in ALL:
            source = at._source(module).read_text()
            if module in OWN_TEMPLATE or not renders.search(source):
                continue
            with self.subTest(module=module):
                self.assertIn(module, RENDERS)
                if "LEAVES" in source:
                    self.assertIn(module, at.EVERY_TYPE)
                for project_type, modules in at.BY_TYPE.items():
                    if f'"{project_type}"' in source:
                        self.assertIn(module, {*at.EVERY_TYPE, *modules}, project_type)

    def test_a_deleted_test_file_falls_back_to_the_version_contract(self):
        self.assertEqual(modules(["tests/test_gone.py"]), [])
        self.assertEqual(at.select(["tests/test_gone.py"]), ["tests.test_version_contract"])
        self.assertEqual(at.select(["tests/test_gone.py"], "fast"), ["tests.test_version_contract"])


class TierTests(unittest.TestCase):
    SLOW = {"tests.test_seeds": 140.0, "tests.test_gate_slot.GateSlotGenerationTest": 11.5,
            "tests.test_promote.PromoteScriptTest.test_a_red_run_tags_nothing_and_says_why": 2.0}

    def setUp(self):
        patch = mock.patch.dict(at.SLOW, self.SLOW, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_fast_tier_leaves_out_each_slow_mark_at_its_level(self):
        fast = at.select(None, "fast")
        self.assertNotIn("tests.test_seeds", fast)
        self.assertNotIn("tests.test_gate_slot", fast)
        self.assertIn("tests.test_gate_slot.GateSlotTest", fast)  # a mark on a class keeps its sibling whole
        self.assertNotIn("tests.test_promote.PromoteScriptTest", fast)
        self.assertIn("tests.test_promote.PromoteScriptTest.test_a_dev_tag_that_is_already_promoted_or_unknown_tags_nothing", fast)
        self.assertIn("tests.test_promote.DecisionTest", fast)
        self.assertIn("tests.test_version_contract", fast)  # no mark: the module, one name
        self.assertEqual(set(), expand(fast) & expand(list(self.SLOW)))

    def test_nightly_and_manual_runs_run_every_test_across_the_two_tiers(self):
        fast, slow = at.select(None, "fast"), at.select(None, "slow")
        self.assertEqual(sorted(slow), sorted(self.SLOW))
        self.assertEqual(every_test_id(), expand(fast) | expand(slow))
        self.assertEqual(set(), expand(fast) & expand(slow))
        self.assertEqual(at.select(None), ALL)  # the whole-suite gate: every module, whole

    def test_a_merge_runs_the_fast_tier_unless_a_critical_path_selects_slow_tests(self):
        python = ["templates/software/python/AGENTS.md.jinja"]
        self.assertEqual([], at.select(python, "slow"))
        self.assertEqual(at.select(python), at.select(python, "fast"))
        self.assertNotIn("tests.test_seeds", at.select(python))
        self.assertEqual(at.select(["something/unknown.txt"]), at.select(None, "fast"))  # unknown: every module, fast tier

    def test_a_critical_path_runs_the_slow_tests_it_selects(self):
        for path in ("copier.yml", "_post_gen.sh", "_ci_caller.py", "_pack_pin.sh", "templates/_base/_apm_yml.part",
                     "_ruleset_keep.sh", "_loop_docs.py", "_post_merge.py"):
            with self.subTest(path=path):
                self.assertEqual(sorted(self.SLOW), sorted(at.select(["docs/x.md", path], "slow")))
                self.assertEqual(ALL, at.select([path]))
                self.assertEqual(at.select(None, "fast"), at.select([path], "fast"))

    def test_a_change_to_the_ci_jobs_partial_runs_the_ci_caller_slow_tests(self):
        # _ci_caller.py compares an old project's ci.yml with what the partial renders, so an edit there can strand every
        # old project's update (#276), and the PR runs the move's slow tests.
        del at.SLOW["tests.test_seeds"]
        at.SLOW["tests.test_seeds.CiCallerTest"] = 10.2  # the mark as SLOW has it
        partial = ["templates/_base/_ci_jobs.yml.jinja"]
        ci_caller = expand(["tests.test_seeds.CiCallerTest"])
        self.assertTrue(ci_caller)
        self.assertLessEqual(ci_caller, expand(at.select(partial, "slow")))
        self.assertLessEqual(ci_caller, expand(at.select(partial)))

    def test_every_script_copier_runs_is_critical(self):
        copier = (at.ROOT / "copier.yml").read_text()
        scripts = set(re.findall(r"src_path \}\}/([\w./-]+)", copier))
        self.assertGreaterEqual(len(scripts), 5)
        self.assertLessEqual(scripts, set(at.critical_paths()))

    def test_a_slow_only_selection_still_runs_a_test_on_the_fast_tier(self):
        at.SLOW["tests.test_new_sh"] = 6.0  # no module imports it
        self.assertEqual(["tests.test_version_contract"], at.select(["tests/test_new_sh.py"], "fast"))
        self.assertEqual([], at.select(["tests/test_new_sh.py"], "slow"))


class SlowMarkTests(unittest.TestCase):
    def test_test_names_finds_what_unittests_loader_finds(self):
        loader = unittest.TestLoader()

        def ids(suite):
            for item in suite:
                yield from ids(item) if isinstance(item, unittest.TestSuite) else [item.id()]

        for module in ALL:
            with self.subTest(module=module):
                found = {f"{module}.{cls}.{name}" for cls, names in at.test_names(module).items() for name in names}
                self.assertEqual(set(ids(loader.loadTestsFromName(module))), found)

    def test_test_names_lists_a_test_method_a_class_inherits_from_another_in_its_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "tests").mkdir()
            (Path(tmp) / "tests/test_probe.py").write_text(
                "import unittest\n\n\nclass Base(unittest.TestCase):\n    def test_a(self):\n        pass\n\n\n"
                "class Child(Base):\n    def test_b(self):\n        pass\n\n\nclass Helper:\n    def test_c(self):\n        pass\n")
            with mock.patch.object(at, "ROOT", Path(tmp)):
                self.assertEqual({"Base": ["test_a"], "Child": ["test_a", "test_b"]}, at.test_names.__wrapped__("tests.test_probe"))

    def test_every_slow_mark_names_a_test_and_cites_a_slow_timing(self):
        tests = every_test_id()
        self.assertTrue(at.SLOW)
        for mark, seconds in at.SLOW.items():
            with self.subTest(mark=mark):
                self.assertTrue(expand([mark]), "names no module, class or test")
                self.assertGreaterEqual(seconds, at.SLOW_AT)
                parents = [mark.rsplit(".", n)[0] for n in range(1, mark.count("."))]
                self.assertFalse(set(parents) & set(at.SLOW), "inside another mark")
        self.assertTrue(tests)

    def test_the_real_tiers_split_the_suite(self):
        fast, slow = at.select(None, "fast"), at.select(None, "slow")
        self.assertEqual(every_test_id(), expand(fast) | expand(slow))
        self.assertEqual(set(), expand(fast) & expand(slow))
        self.assertEqual(expand(slow), expand(list(at.SLOW)))


class CliTests(unittest.TestCase):
    def run_cli(self, *args: str) -> list[str]:
        out = subprocess.run([sys.executable, str(at.ROOT / "scripts/affected_tests.py"), *args],
                             capture_output=True, text=True, check=True)
        return out.stdout.split()

    def test_no_base_or_a_bad_base_selects_everything(self):
        self.assertEqual(self.run_cli(), ALL)
        self.assertEqual(self.run_cli("0" * 40), ALL)
        self.assertEqual(self.run_cli("deadbeef" * 5), ALL)
        self.assertEqual(self.run_cli("--tier", "fast"), at.select(None, "fast"))
        self.assertEqual(sorted(self.run_cli("--tier", "slow", "deadbeef" * 5)), sorted(at.SLOW))

    def test_a_real_diff_in_a_fresh_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            clone = Path(tmp) / "c"
            git = lambda *a: subprocess.run(["git", "-C", str(clone), *a], check=True, capture_output=True, text=True)  # noqa: E731
            subprocess.run(["git", "clone", "-q", str(at.ROOT), str(clone)], check=True)
            (clone / "scripts").mkdir(exist_ok=True)
            (clone / "scripts/affected_tests.py").write_text((at.ROOT / "scripts/affected_tests.py").read_text())
            commit = lambda m: (git("add", "-A"), git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", m))  # noqa: E731
            commit("script")
            base = git("rev-parse", "HEAD").stdout.strip()
            select = lambda b, *tier: subprocess.run([sys.executable, str(clone / "scripts/affected_tests.py"), *tier, b],  # noqa: E731
                                                     capture_output=True, text=True, check=True).stdout.split()
            (clone / "docs").mkdir(exist_ok=True)
            (clone / "docs/x.md").write_text("x\n")
            commit("docs")
            self.assertEqual(select(base), ["tests.test_version_contract"])
            self.assertEqual(select(base, "--tier", "slow"), [])
            empty = subprocess.run([sys.executable, str(clone / "scripts/affected_tests.py"), "--tier", "slow", base],
                                   capture_output=True, text=True, check=True)
            self.assertEqual("", empty.stdout)  # not even a newline: the workflow's guard tests for ''
            tip = git("rev-parse", "HEAD").stdout.strip()
            # a rollback: the old tip is a descendant, and the endpoint diff still shows the change
            (clone / "templates").mkdir(exist_ok=True)
            (clone / "templates/t.txt").write_text("t\n")
            commit("template")
            old_tip = git("rev-parse", "HEAD").stdout.strip()
            git("reset", "-q", "--hard", tip)
            self.assertEqual(modules_of(select(old_tip)), modules_of(at.select(["templates/t.txt"])))
            self.assertEqual(select(old_tip, "--tier", "fast"), select(old_tip))  # no critical path: the fast tier
            # a rename out of templates/ lists the old path too
            (clone / "templates/m.txt").write_text("m\n" * 20)
            commit("add")
            before = git("rev-parse", "HEAD").stdout.strip()
            git("mv", "templates/m.txt", "docs/m.txt")
            commit("move")
            self.assertEqual(modules_of(select(before)), modules_of(at.select(["templates/m.txt"])))
            # a critical path runs its slow tests on the slow tier
            (clone / "_post_gen.sh").write_text((clone / "_post_gen.sh").read_text() + "\n")
            commit("post-gen")
            self.assertEqual(sorted(select(before, "--tier", "slow")), sorted(at.SLOW))


if __name__ == "__main__":
    unittest.main()
