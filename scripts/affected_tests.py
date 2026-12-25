#!/usr/bin/env python3
"""Print the root tests a change touches, one dotted name per line (a module, a class or one test).

Usage: affected_tests.py [--tier fast|slow] [BASE_SHA]

Each changed path selects the test modules that cover it (PATHS); a changed test module selects itself and every
module that imports it, since they share its helpers. A path PATHS doesn't know selects every module, so a new path is
never silently untested. With no BASE_SHA, or when git can't diff against it, every module is selected and counts as
critical: the run can't tell what changed, so it runs everything.

SLOW marks the tests too slow for a merge's CI: a PR and a push to main run them only where a CRITICAL path (one that
breaks every adopter's update) selects them; the nightly and a manual run, which pass no base, run them all.
  (no --tier)  the tests a merge runs: the selection's fast tests plus the slow tests its critical paths select.
               With no base that is every test (the whole-suite gate).
  --tier fast  the selection's fast tests (CI's job verify, whose time limit is sized from them).
  --tier slow  the slow tests its critical paths select (CI's job verify-slow); may print nothing.
A selection that leaves no test (a deleted test file, or only slow tests on the fast tier) prints the version
contract instead, unless the tier is slow, so a run of the output never falls back to unittest's discovery.

Needs only git and the standard library.
"""
from __future__ import annotations

import argparse
import ast
import functools
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FALLBACK = "tests.test_version_contract"
EVERY = ("*",)  # every test module


def _tests(*names: str) -> tuple[str, ...]:
    return tuple(f"tests.test_{name}" for name in names)


# The modules that render a project of every template type (they loop over LEAVES), or read every type's files.
EVERY_TYPE = _tests("agent_layer_generation", "copier_update_workflow", "gate_slot", "head_proof_paths", "issue_templates", "loop_switch",
                    "narrowed_ci", "pr_title", "template_format", "version_contract", "workflow_policy", "yaml_layout")
# Besides EVERY_TYPE, the modules that render one type: by its name, or as render()'s and template_repo()'s default.
BY_TYPE = {
    "software/python": _tests("adopt_merge", "agent_mise_tasks", "cloud_environment_merge", "cloud_precommit_guards", "compiled_update",
                              "diff_cover_reformat", "existing_files", "gate_rehearsal", "loop_defaults", "pack_declared_lines", "python_selector", "seeds", "skills_installed", "worktree_agent_sync", "yaml_layout_e2e", "yaml_layout_migration"),
    "software/node": _tests("agent_mise_tasks", "cloud_precommit_guards", "loop_defaults", "seeds"),
    "software/java": _tests("cloud_precommit_guards"),
    "data/dbt": _tests("cloud_precommit_guards", "seeds"),
    "authoring/content": _tests("cloud_precommit_guards", "loop_defaults", "seeds"),
    "ai/skills": _tests("cloud_precommit_guards"),
    "ai/mcp": _tests("cloud_precommit_guards", "seeds"),
    "infra/terraform": _tests("agent_mise_tasks", "seeds"),
    "apple/xcode": _tests("cloud_precommit_guards", "seeds"),
}
# Every module that renders the template, or reads its files: what a change to a part every type shares can break.
RENDERS = tuple(sorted({*EVERY_TYPE, *(module for modules in BY_TYPE.values() for module in modules)}))
VERSION_CONTRACT = (FALLBACK,)

# (path prefix, the modules that cover it), most specific first: the first match wins.
PATHS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("scripts/affected_tests.py", EVERY),  # it decides what runs
    (".github/workflows/ci.yml", EVERY),  # it sets up every test's run
    (".github/", _tests("promote", "version_contract", "workflow_policy")),
    ("tests/conftest.py", EVERY),
    ("tests/fixtures/", EVERY),
    *((f"templates/{name}/", EVERY_TYPE + modules) for name, modules in BY_TYPE.items()),
    ("templates/", RENDERS),  # _base, _lang, _loop: parts every type includes
    ("README.md", _tests("adopt_merge", "agent_layer_generation", "compiled_update", "copier_update_workflow",
                         "existing_files", "version_contract", "workflow_policy")),  # they read its steps and notes
    ("examples/", _tests("agent_layer_generation", "version_contract", "workflow_policy")),
    ("skills/", _tests("agent_layer_generation", "bootstrap_local_source")),
    ("new.sh", _tests("new_sh")),
    ("scripts/next_tag.py", _tests("next_tag")),
    ("scripts/promote.py", _tests("promote")),
    ("docs/", VERSION_CONTRACT),
    (".claude-plugin/", VERSION_CONTRACT),
    (".gitignore", VERSION_CONTRACT),
    (".gatekeeper.yml", VERSION_CONTRACT),
)

# A change here breaks every adopter's next copier update, so it selects every module and runs their slow tests on the
# PR too: the questions, post-generation, its helpers, the pack pin (_pack_pin.sh, and the apm.yml line it pins), the
# CI jobs partial (_ci_caller.py moves an old project's ci.yml only when its jobs match what the partial renders, so an
# edit there can strand every old project, as #272 did: #276), and each script copier.yml runs as a migration or task
# (read from copier.yml, so a new migration is critical at once).
CRITICAL = ("copier.yml", "_post_gen.sh", "_ci_caller.py", "templates/_base/_ci_jobs.yml.jinja", "_pack_pin.sh",
            "templates/_base/_apm_yml.part")

# A test is slow at SLOW_AT seconds or more of its own time; a class or module whose tests are all slow is marked as one,
# with their sum. A mark names a module, a class or a test. The seconds are GitHub's ubuntu-latest, the whole suite in
# one process with `python3 -m unittest --durations 0` (manual run 48565430711 of ci.yml, 2026-12-10). Every CI run
# prints these lines, so a nightly's log re-measures them: move a mark when its test crosses SLOW_AT.
SLOW_AT = 2.0
SLOW: dict[str, float] = {
    "tests.test_adopt_merge": 35.2,
    "tests.test_diff_cover_reformat": 18.0,  # a cloud VM
    "tests.test_worktree_agent_sync": 7.1,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_a_named_repository_guards_every_workflow_job_and_an_empty_one_changes_nothing": 3.7,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_additional_agent_adapter_preserves_payload_and_dependency": 3.0,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_an_update_from_v0_18_0_moves_the_instructions_to_agents_md_and_keeps_the_projects_line": 6.0,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_approvals_acts_on_a_relay_that_ran_and_on_ci_only_for_a_pr_into_the_default_branch": 2.3,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_copier_update_merges_the_root_instructions_and_keeps_deleted_ones_deleted": 5.7,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_disabled_engineering_workflow_converges_and_freezes": 5.6,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_disabled_layer_is_absent_from_every_leaf": 5.0,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_each_leaf_ignores_the_personal_files_and_targets_antigravity": 7.2,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_each_leaf_turns_the_loop_on_with_one_line_in_agents_md": 12.1,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_engineering_workflow_converges_offline_for_claude_and_codex": 10.7,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_every_leaf_lands_through_a_ruleset_requiring_its_own_jobs": 6.7,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_every_leaf_renders_a_hook_config_that_passes_its_own_eof_lint": 11.5,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_every_pack_script_a_rendered_project_calls_exists_at_the_pinned_pack": 7.5,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_gate_script_is_asked_only_for_the_apple_leaf": 2.7,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_no_template_helper_lands_in_a_render": 6.0,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_post_gen_leaves_an_existing_repos_hooks_alone_and_a_fresh_repo_gets_its_own": 98.7,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_post_gen_locks_a_uv_project_outside_the_python_leaves": 11.5,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_post_gen_starts_a_fresh_repo_on_the_default_branch_answer": 5.0,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_render_keeps_hand_written_root_files_and_compiles_nothing": 6.6,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_renders_need_no_fix_from_the_first_commits_fixers": 6.5,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_setup_dev_hooks_skip_a_worktree_without_the_config": 5.4,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_swift_keeps_four_space_indentation_in_every_leaf": 5.9,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_the_generic_linters_are_one_definition_with_mise_or_without": 12.0,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_the_default_branch_answer_replaces_main_everywhere_the_loop_names_a_branch": 16.1,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_the_loops_pr_workflows_run_only_for_prs_into_the_default_branch": 5.0,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_the_rendered_loop_line_is_the_pinned_packs_line_word_for_word": 6.1,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_vendored_intake_sees_the_edits_once_apm_yml_ref_is_ahead_of_the_lock": 5.8,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_vendored_layer_takes_a_local_skill_edit_through_intake_offline": 13.9,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_vendored_refresh_keeps_an_edit_to_a_file_the_release_removes_as_a_patch_from_dev_null": 8.0,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_vendored_sync_keeps_a_newer_edit_to_a_skill_the_release_removes": 8.5,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_vendored_sync_removes_a_dropped_edit_to_a_skill_the_release_removes": 9.1,
    "tests.test_agent_layer_generation.AgentLayerGenerationTest.test_without_ci_only_approvals_is_written_and_merges_wait_for_it_alone": 3.1,
    "tests.test_agent_layer_generation.PackVersionOwnershipTest.test_a_project_generated_from_the_template_that_set_the_ref_keeps_its_ref_through_update": 3.0,
    "tests.test_agent_layer_generation.PackVersionOwnershipTest.test_a_projects_own_pin_and_preset_line_survive_a_template_update_to_those_files": 2.8,
    "tests.test_agent_layer_generation.PackVersionOwnershipTest.test_an_update_moves_a_next_pinned_projects_preset_after_the_merge": 2.8,
    "tests.test_agent_mise_tasks.AgentMiseTasksTest.test_check_passes_in_a_generated_python_project_and_check_lint_fails_on_what_a_hook_finds": 287.6,  # a developer machine, with the hooks' installs
    "tests.test_agent_mise_tasks.AgentMiseTasksTest.test_ci_parts_selects_parts_by_the_files_changed_since_the_merge_base": 2.4,
    "tests.test_agent_mise_tasks.AgentMiseTasksTest.test_setup_github_requires_loop_check_and_loop_lint_for_a_fresh_and_a_pristine_updated_project": 4.6,
    "tests.test_agent_mise_tasks.AgentMiseTasksTest.test_setup_github_requires_the_bare_checks_of_a_ci_yml_the_update_could_not_move": 5.4,
    "tests.test_agent_mise_tasks.AgentMiseTasksTest.test_sync_deploys_a_missing_file_git_ignores_and_refuses_one_it_tracks": 2.4,
    "tests.test_compiled_update": 17.0,
    "tests.test_copier_update_workflow.CopierUpdateWorkflowTest.test_every_leaf_renders_valid_copier_update_workflow": 7.0,
    "tests.test_copier_update_workflow.CopierUpdateWorkflowTest.test_workflow_does_not_clobber_human_resolution_on_rolling_branch": 3.2,
    "tests.test_existing_files.ExistingFilesTest.test_seeds_stay_the_repos_and_merge_files_keep_its_lines_after_adopt_and_update": 3.2,
    # #387, measured in a cloud session with --durations 0
    "tests.test_gate_rehearsal.CanaryTest.test_a_refused_approval_record_asks_for_a_re_run_before_any_revert": 26.0,
    "tests.test_gate_rehearsal.CanaryTest.test_it_judges_an_open_pr_and_names_the_commit_to_revert": 24.1,
    "tests.test_gate_rehearsal.IncidentTest.test_the_current_release_passes_on_a_missing_proof_and_writes_nothing": 23.7,
    "tests.test_gate_rehearsal.IncidentTest.test_the_old_release_fails_with_the_gates_refusal": 19.7,
    "tests.test_gate_rehearsal.RehearsalTest.test_a_refused_approval_record_is_named_with_the_way_out_and_a_refused_read_is_not": 30.0,
    "tests.test_gate_rehearsal.RehearsalTest.test_an_unreadable_policy_fails_with_the_refusal": 23.4,
    "tests.test_gate_rehearsal.RehearsalTest.test_each_path_of_the_gates_setup_is_rehearsed": 3.3,
    "tests.test_gate_rehearsal.RehearsalTest.test_only_a_refused_write_behind_the_gates_error_gets_the_reason": 5.0,
    "tests.test_gate_rehearsal.RehearsalTest.test_only_a_decision_passes": 2.6,
    "tests.test_gate_rehearsal.RehearsalTest.test_removing_the_install_from_the_approvals_path_fails": 12.5,
    "tests.test_gate_slot.GateSlotGenerationTest.test_every_template_runs_check_unit_through_an_executable_gate_slot": 5.8,
    "tests.test_gate_slot.GateSlotTest.test_a_gate_that_waited_sizes_itself_to_the_load_when_it_starts": 2.1,
    "tests.test_gate_slot.GateSlotTest.test_a_slot_of_another_directory_does_not_count": 2.1,
    "tests.test_gate_slot.GateSlotTest.test_two_gates_run_one_after_the_other_and_the_second_says_it_waits": 3.1,
    # measured in a cloud session with --durations 0
    "tests.test_head_proof_paths.HeadProofPathsTest.test_no_seed_asks_a_head_proof_and_only_app_types_offer_one": 15.6,
    "tests.test_head_proof_paths.HeadProofPathsTest.test_the_uncommented_block_passes_the_packs_checks_and_matches_only_end_to_end_tests": 6.2,
    "tests.test_issue_templates.LoopOffFormsTest.test_a_project_without_the_loop_gets_minimal_forms_and_no_loop_files": 5.5,
    "tests.test_loop_switch.LoopOffTest.test_a_project_with_the_loop_off_has_no_loop_files_and_no_loop_text": 5.7,
    "tests.test_loop_switch.LoopOffTest.test_the_loop_is_on_by_default_and_owns_the_same_files_in_every_template": 6.0,
    "tests.test_loop_switch.LoopSwitchTest": 22.5,
    "tests.test_loop_switch.MigrationTest": 29.1,
    "tests.test_narrowed_ci.LintFloorTests.test_check_lint_has_no_path_filter": 6.4,
    "tests.test_narrowed_ci.NarrowedCiTest.test_a_loop_off_workflow_of_every_template_passes_actionlint_and_zizmor": 6.6,
    "tests.test_narrowed_ci.NarrowedCiTest.test_every_leaf_narrows_a_pr_and_a_push_and_runs_the_full_parts_nightly": 6.0,
    "tests.test_narrowed_ci.NarrowedCiTest.test_loop_check_fails_when_the_narrowed_run_or_the_nightly_failed_or_was_cancelled": 3.9,
    "tests.test_narrowed_ci.NarrowedCiTest.test_the_policy_narrows_ci_and_seeds_a_selector_per_language": 3.4,
    "tests.test_narrowed_ci.NarrowedCiTest.test_narrowing_is_the_packs_reading_of_the_policy_in_every_spelling": 2.8,
    "tests.test_narrowed_ci.NarrowedCiTest.test_the_narrowed_run_runs_beside_the_plans_parts_and_the_check_waits_for_it": 13.3,
    "tests.test_narrowed_ci.NarrowedCiTest.test_without_the_loop_ci_is_unchanged": 3.4,
    "tests.test_next_tag.CopierFollowsDevTagsTest.test_a_project_pins_a_dev_tag_with_vcs_ref_and_a_plain_update_stays_on_stable": 3.8,
    "tests.test_python_selector.Issue3224Test.test_a_change_in_a_symlinked_directorys_target_selects_the_tests_pytest_reaches_through_the_link": 2.4,
    "tests.test_python_selector.Issue3224Test.test_collect_in_virtualenv_in_addopts_lists_the_virtualenvs_tests_as_pytest_does": 2.1,
    "tests.test_python_selector.OldestPythonTest.test_the_selector_reads_its_rules_and_selects_on_python_3_10": 2.0,
    "tests.test_python_selector.PytestCollectionTest.test_the_selector_lists_the_test_files_pytest_collects": 12.5,
    "tests.test_seeds.AdrSeedTest.test_a_fresh_project_gets_the_seed_and_keeps_it_beside_the_adrs_it_adds": 4.9,
    "tests.test_seeds.AdrSeedTest.test_adopting_into_a_repo_with_its_own_adrs_leaves_the_folder_as_it_was": 4.3,
    "tests.test_seeds.AdrSeedTest.test_an_update_does_not_add_the_seed_to_an_adopted_repo": 5.2,
    "tests.test_seeds.CiCallerTest": 10.2,
    "tests.test_seeds.MiseMergeTest": 14.1,  # #265's tests: this VM's times, not ubuntu-latest's
    "tests.test_seeds.PrTemplateSeedTest": 62.0,
    "tests.test_seeds.StarterSeedTest": 20.7,
    "tests.test_workflow_policy.WorkflowPolicyTest.test_ghalint_passes_on_a_generated_project_of_every_template": 12.6,
    "tests.test_workflow_policy.WorkflowPolicyTest.test_the_generated_check_fails_on_a_job_without_timeout_minutes": 3.3,
    # #252's modules, measured on GitHub as the rest: verify-slow of PR #256's CI run 48599456932 (2026-12-10), which ran
    # the slow tier with --durations 0. The e2e class is one mark, its setUpClass's mise install and agent:sync (about a
    # minute, on the network) being what makes each of its tests slow; the sum is its tests' own time.
    "tests.test_yaml_layout.YamlLayoutTest.test_each_type_generates_the_yaml_layout_with_the_loop_on_and_none_of_it_off": 12.4,
    "tests.test_yaml_layout.YamlLayoutTest.test_nothing_reads_the_old_docs_agents_paths": 7.1,
    "tests.test_yaml_layout.YamlLayoutTest.test_the_floor_pack_loads_each_seed_with_no_ignored_or_deprecated_line": 48.6,
    "tests.test_yaml_layout_e2e.YamlLayoutE2ETest": 77.2,
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_a_project_that_kept_the_seeds_gets_the_new_seeds": 4.3,
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_a_value_that_cant_be_converted_stops_the_update_with_nothing_changed": 13.8,
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_an_old_file_and_its_destination_both_holding_the_projects_content_stop_the_update": 11.0,
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_an_update_from_the_latest_dev_release_converts_every_setting_and_keeps_the_prose": 7.9,
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_an_update_from_the_latest_stable_release_converts_every_setting_and_keeps_the_prose": 7.2,
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_an_update_raises_a_range_pin_and_its_sibling_packs_to_the_floor": 3.0,
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_an_updated_project_fails_a_required_check_until_it_re_vendors": 3.7,
    # #266's copier-update tests, measured in a cloud session with --durations 0 (not yet on GitHub: a nightly re-measures)
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_the_issue_forms_list_the_converted_components": 11.9,
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_a_converted_file_the_old_template_never_rendered_is_deleted": 9.4,
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_the_older_cloud_setup_name_moves_and_is_deleted": 9.2,
    "tests.test_yaml_layout_migration.YamlLayoutMigrationTest.test_both_cloud_setup_names_with_the_projects_edits_stop_the_update": 7.1,
}


def all_modules() -> list[str]:
    return sorted(f"tests.{p.stem}" for p in (ROOT / "tests").glob("test_*.py"))


def _source(module: str) -> Path:
    return (ROOT / module.replace(".", "/")).with_suffix(".py")


def critical_paths() -> tuple[str, ...]:
    """CRITICAL, plus each root script copier.yml runs as a migration or task."""
    text = (ROOT / "copier.yml").read_text() if (ROOT / "copier.yml").exists() else ""
    return CRITICAL + tuple(sorted(set(re.findall(r"src_path \}\}/([\w./-]+)", text)) - set(CRITICAL)))


@functools.cache
def _imported_by() -> dict[str, set[str]]:
    """Each tests.<name> module another test module imports, and the modules importing it."""
    imports: dict[str, set[str]] = {}
    for name in all_modules():
        for node in ast.walk(ast.parse(_source(name).read_text())):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("tests."):
                imports.setdefault(node.module, set()).add(name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("tests."):
                        imports.setdefault(alias.name, set()).add(name)
    return imports


def importers(module: str) -> set[str]:
    """The modules that import `module`, directly or through another importer: a helper's change reaches them."""
    imports = _imported_by()
    found: set[str] = set()
    todo = [module]
    while todo:
        for name in imports.get(todo.pop(), set()) - found:
            found.add(name)
            todo.append(name)
    return found - {module}


def covering(path: str, critical: tuple[str, ...]) -> tuple[set[str], bool]:
    """The modules a changed path selects, and whether its slow tests run on a merge too."""
    if path in critical:
        return set(all_modules()), True
    if path.startswith("tests/test_") and path.endswith(".py"):
        module = "tests." + Path(path).stem
        return {module} | importers(module), False
    for prefix, modules in PATHS:
        if path.startswith(prefix):
            return set(all_modules() if modules == EVERY else modules), False
    return set(all_modules()), False


@functools.cache
def test_names(module: str) -> dict[str, list[str]]:
    """The module's test classes and their test methods, read from its source, as unittest's loader finds them."""
    classes = {node.name: node for node in ast.parse(_source(module).read_text()).body if isinstance(node, ast.ClassDef)}

    def bases(node: ast.ClassDef) -> list[str]:
        return [base.id if isinstance(base, ast.Name) else base.attr for base in node.bases
                if isinstance(base, (ast.Name, ast.Attribute))]

    def is_test(name: str) -> bool:
        return name.endswith("TestCase") or (name in classes and any(is_test(base) for base in bases(classes[name])))

    def methods(name: str) -> list[str]:
        node = classes[name]
        own = [item.name for item in node.body
               if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test")]
        inherited = [method for base in bases(node) if base in classes for method in methods(base)]
        return sorted(set(own + inherited))

    return {name: methods(name) for name in classes if is_test(name) and methods(name)}


def split(module: str) -> tuple[list[str], list[str]]:
    """A module's (fast, slow) tests, each list as coarse as SLOW allows: the module, its classes, or single tests."""
    marks = [mark for mark in SLOW if mark == module or mark.startswith(module + ".")]
    if not marks:
        return [module], []
    if module in SLOW:
        return [], [module]
    fast: list[str] = []
    slow: list[str] = []
    for name, methods in test_names(module).items():
        cls = f"{module}.{name}"
        if cls in SLOW:
            slow.append(cls)
        elif not any(mark.startswith(cls + ".") for mark in marks):
            fast.append(cls)
        else:
            for method in methods:
                (slow if f"{cls}.{method}" in SLOW else fast).append(f"{cls}.{method}")
    return fast, slow


def affected(changed: list[str] | None) -> tuple[list[str], set[str]]:
    """The existing modules a change selects, and those of them a critical path selects; `changed` None: unknown."""
    if changed is None:
        return all_modules(), set(all_modules())
    modules: set[str] = set()
    critical: set[str] = set()
    paths = critical_paths()
    for path in changed:
        found, is_critical = covering(path, paths)
        modules |= found
        if is_critical:
            critical |= found
    return sorted(m for m in modules if _source(m).exists()), critical


def select(changed: list[str] | None, tier: str | None = None) -> list[str]:
    """The tests a change runs on `tier` (see the module docstring); `changed` None means it is unknown."""
    modules, critical = affected(changed)
    tests: list[str] = []
    for module in modules:
        if tier is None and module in critical:  # all of it: one name, not its pieces
            tests.append(module)
            continue
        fast, slow = split(module)
        if tier != "slow":
            tests += fast
        if tier == "slow" and module in critical:
            tests += slow
    return tests or ([] if tier == "slow" else [FALLBACK])


def changed_files(base: str) -> list[str] | None:
    # Two-dot (endpoints), so a rollback or force push shows what changed; --no-renames lists
    # both paths of a move, so a template moved into docs/ still selects every module.
    done = subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", "--no-renames", base, "HEAD"],
                          capture_output=True, text=True)
    return done.stdout.split() if done.returncode == 0 else None


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--tier", choices=("fast", "slow"))
    parser.add_argument("base", nargs="?", default="")
    args = parser.parse_args(argv)
    changed = changed_files(args.base) if args.base.strip("0") else None
    tests = select(changed, args.tier)
    if tests:  # nothing at all for an empty slow tier, which the workflow's `!= ''` guard reads
        print("\n".join(tests))


if __name__ == "__main__":
    main(sys.argv[1:])
