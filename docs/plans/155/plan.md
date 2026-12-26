# Fast tests

> Historical record once merged: read it only to understand why a change was made.

## Summary

**Use it:** Run `.venv/bin/python -m pytest tests -q -n auto --dist worksteal -m 'not slow'` while you work: about 2 minutes on four CPUs. Leave out `-m 'not slow'` for the whole suite: about 5 minutes. The commands `verify.fast` and `verify.dod` do exactly that, so a phase merge waits for the fast tier and a stop or a pull request for the whole suite.

**Scope:** This repository's tests and pytest settings, its profile, two workflows and the docs that name the commands. The tests run in parallel, the most expensive ones wait less, and `verify.fast` becomes a real fast tier. New for authors: CI fails when a test without the marker `slow` takes over 10 seconds. No test is removed, skipped or moved out of CI. The `tld` package and the playbooks do not change, and of the verify runner only its acceptance script: two checks could pass wrongly on a busy CPU. So there is no spec change and no architecture change.

**Security:** The pull request changes the profile `.tld/toolkit.yaml` and the workflows `.github/workflows/test.yml` and `.github/workflows/verify-runner-suite.yml`. It adds two pinned test dependencies, `pytest-xdist` and `execnet`, both by the pytest project; a deployed verification seed must be rebuilt to hold them. The acceptance script's checks for leftover processes become stricter (3.3).

**Performance:** Measured with a prototype on four CPUs: the whole suite from about 33 minutes to 5 min, the fast tier 1 min 41 s. On one CPU, as in the verify runner: about 16 and 6 to 7 minutes, where each run takes 24 to 34 today. CI pays for coverage on top.

**Review focus:** Tests that never shared a machine now run side by side (3.1). The shared-repository check compares files instead of asking git (3.2). Most joined-path tests run without a verification seed (3.3). What the fast tier leaves out, and how the runner suite now judges its two runs (3.4, 3.5).

## Goal

A change to this repository gets its test verdict in minutes, not in an hour. Today one full run takes 20 to 35 minutes, and the pipeline runs it again and again: after every phase merge, in the final review, at the definition of done and at every stop. Tracking issue: https://github.com/tkcs-lab/tkcs-lab-devflow/issues/155

## Current state

This branch is built on `main` at `e9f2fa5`, which holds the merged verify runner (pull request 156): 10850 tests. The profile of cause 3 and the rows marked * were measured at `fa6a3d7`, shortly before that merge (10709 tests); everything else at `e9f2fa5`.

| Where | Time |
|---|---|
| CI, pytest step (4 vCPU, coverage), last run on `main` | 28 minutes (3.11), 25 minutes (3.13) |
| Real verify runner in CI, 1 CPU | 48 minutes per check, which is two runs of about 24 minutes |
| Verify runner stand-in, 1 CPU (plan 153) | 34 minutes per run |
| Local, 4 CPUs, one process * | about 33 minutes (extrapolated from the first 6%) |

Four causes:

1. **One process.** pytest uses one CPU; `docs/plans/153/plan.md` measured the same 32 to 34 minutes with 1, 2 and 4 CPUs. Parallel runs fail at collection, because `tests/core/test_guard_mutations.py:19` builds test names from an unseeded random generator, so every worker collects different tests.
2. **`verify.fast` is the full suite.** In `.tld/toolkit.yaml` it is the same command as the first `verify.dod` entry, so every merge pays the full price. The reports of plan 153 say workers "did not finish the full suite" (`docs/plans/153/deviations.md`).
3. **A few tests hold most of the time.** 1602 test-seconds in total; 201 tests of one second or more hold 1139 of them. `tests/adapters/opencode/test_native_reliability.py` alone holds 623: its fixtures install a Python environment into every fresh tree, although one test checks that.
4. **Every guard test pays for git.** `tests/conftest.py` (`_repo_state`) starts two git processes before and two after every test that uses `feature_repo` or `main_repo`.

The marker `slow` exists and 170 test functions carry it, but no profile or CI command selects on it; only the mutation check does (`tests/mutation/run_mutants.py`). Nothing tells an author that a new test is slow. Tests marked today stay marked, except in one file (3.4).

Prototype results, 4 CPUs, no test left out:

| Step | Full suite | Test-seconds |
|---|---|---|
| 4 workers, seeded names * | 7 min 16 s | 1602 |
| plus 3.2 and 3.3 * | 4 min 39 s | 985 |
| the final design of 3.2 to 3.4, full suite | 5 min | |
| the same, fast tier (`-m 'not slow'`) | 1 min 41 s | |
| 4 workers with coverage, before 3.2 * | 6 min 49 s, 93.3% covered (serial CI: 93.3%, floor 90) | 1466 |
| one CPU *, before the last corrections of 3.3 and 3.4 (they add tests to the fast tier) | full 16 min 24 s, fast 6 min 21 s | |

Three tests failed in each full parallel run for one reason: the prototype's virtual environment was in a directory only root may enter (`test_install_check` twice, `test_install_opencode_cli` once); with a readable interpreter they pass. The one-CPU run and the runs on `e9f2fa5` found three races on a busy machine, one in the acceptance script and two in tests of the verify runner; 3.3 fixes them. Two more full runs on `e9f2fa5` with these fixes (4 min 49 s and 5 min; the first one took 4 min 33 s) showed only the three failures of the virtual environment.

## Design

### 3.1 Parallel runs

`tests/requirements.txt` gains `pytest-xdist==3.9.0` and `execnet==2.1.2`. Every full command carries `-n auto --dist worksteal`. The flags are in the commands, not in `addopts`: a targeted `pytest -k x` starts faster without workers, and nested pytest runs of the tests must not inherit them.

`-n auto` normally counts the CPUs of the machine and ignores a container's quota, so it would start one worker per host CPU in the one-CPU verifier. A hook in `tests/conftest.py` gives the count instead. On one CPU it returns 0, and xdist then runs the tests in the pytest process itself, as today. `tests/workers.py`, in full:

```python
"""How many pytest-xdist workers `-n auto` starts: the CPUs this process may really use (tests/conftest.py)."""
from __future__ import annotations

import os
from pathlib import Path

CPU_MAX = Path("/sys/fs/cgroup/cpu.max")
MAX_WORKERS = 8  # more gain little here and cost memory


def worker_count(affinity: int, cpu_max: str | None, override: str | None) -> int:
    """`affinity`: usable CPUs. `cpu_max`: text of the cgroup v2 file cpu.max, None when there is none. `override`: the
    value of PYTEST_XDIST_AUTO_NUM_WORKERS. 0 means no workers: the tests run in the pytest process itself."""
    if override and override.strip().isdigit():
        return int(override)
    cpus = affinity
    fields = (cpu_max or "").split()
    if len(fields) == 2 and fields[0].isdigit() and fields[1].isdigit() and int(fields[1]) > 0:
        cpus = min(cpus, int(fields[0]) // int(fields[1]))
    return 0 if cpus <= 1 else min(cpus, MAX_WORKERS)


def detect() -> int:
    try:
        cpu_max = CPU_MAX.read_text()
    except OSError:
        cpu_max = None
    affinity = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    return worker_count(affinity, cpu_max, os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS"))
```

The hook, placed after the `sys.path` loop of `tests/conftest.py`:

```python
@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config):
    """`-n auto`: the CPUs of the cgroup quota, not of the machine; 0 (no workers) on one CPU."""
    import workers
    return workers.detect()
```

This takes up the "parallel tests" half of decision O1 of plan 153. The other half, more CPUs for the verifier, stays deferred; when it comes, the worker count follows the quota without a change here.

Rejected: a fixed `-n 4` (wrong in the verifier); running only the tests a change touches (tests start subprocesses and read playbooks and docs, so no import graph finds them all); splitting CI into more jobs (the required check names are per Python version, and the parallel run is short enough); rerunning failed tests (it hides races).

### 3.2 The shared repositories without git processes

`_repo_state(path)` walks the repository itself: for every entry its relative path, `st_mode`, and for non-directories `st_size` and `st_mtime_ns` (`os.lstat`), sorted, plus the bytes of `.git/HEAD` and `.git/config`. Exactly three paths are left out: `.git/index`, `.git/tld/trusted.json` (the guards' cache, refreshed on a timer) and the directory entry `.git/tld` itself, which the guards create for that cache. Every other file in `.git/tld` counts. The state is taken once when the session fixture builds the repository and compared after each test, not before. The index is compared by its bytes, and only when those differ by the output of `git ls-files -s`, because `git status` may rewrite the index with the same content. After a violation the stored state is replaced by the current one, so only the test that made the change fails.

The check is stricter than today: it also sees a rewritten file with unchanged content and changes to refs and objects.

### 3.3 The expensive tests

| Test file | Change | Test-seconds before, after |
|---|---|---|
| `test_native_reliability.py` | the fixtures `joined` and `verified` run without a verification seed; a new fixture `installed` keeps the seed for the two tests that need it: the offline install, and the budget test that goes through a retry, an interrupt, a refused resume and a resume | 623, about 200 |
| `test_install_sh.py` | the installer's test hook `TLD_VENV_ARGS` builds the virtual environment without a fresh pip; the test that proves a working install keeps the real one | 68, 18 |
| `test_hook_no_force_push.py` | the two halves of `test_slow_git_config_still_denies`, each waiting out a 15 s budget, run side by side; both bounds stay | 33, 17 |
| `test_verify_runner_accept.py` | its two complete acceptance runs, which mostly wait, run side by side in one fixture | 35, 21 |
| `test_native_entry.py` | the fake servers stop within 0.02 s instead of 0.5 s (`poll_interval`) | 32, 28 |

The seed itself stays covered: a first attempt, a retry and a resume by the two `installed` tests, its failures by the fixtures that pass `failing=`, `test_verify_seed.py` and `test_verify_seed_tools.py`. Total coverage with this change was 93.3%.

**A race in the acceptance script.** `check_cancel` and `check_detached_child` of `deploy/verify-runner/acceptance/accept.py` look for a leftover child by a token on its command line. `subprocess.Popen` returns before the kernel shows that command line, so on a busy CPU the look comes too early, finds nothing and reports a pass: the check of the sandbox's cleanup is wrong in the unsafe direction. It made one test fail in the one-CPU run. With two runs at a time on one CPU, `cancel` passed wrongly in 2 of 10 runs of today's script and in 0 of 10 with the fix. In both probes, `HOLD_PROBE` and `DETACH_PROBE`, the parent keeps the `Popen` object as `child` and, before it prints or ends, runs:

```python
# Popen returns before the kernel shows the child's command line, and the caller looks for the token there
deadline = time.monotonic() + 10
while token.encode() not in open('/proc/%d/cmdline' % child.pid, 'rb').read():
    if time.monotonic() > deadline:
        sys.exit('the child does not show its command line')
    time.sleep(0.01)
```

**Two races in tests of the verify runner.** Both appear only on a busy machine; the code under test is right.

- `test_cancel_while_the_job_starts_reaches_close_and_starts_nothing_further` (`test_verify_runner_launcher.py`) expects no frame at all after a cancel. `_Watch.lose` sets `cancel` before it shuts the connection down, so the main thread can still send its one failure frame, which is true and harmless. With a delay forced between the two steps 6 of the 12 cases fail: `volume`, `between` and `started`, each with `abort` or `deadline`. Only those six accept no frame or exactly that one frame; the other six still accept none. With this, all 12 pass with and without the forced delay.
- `test_verify_runner_accept_cancel_waits_for_the_start_and_the_end` (`test_verify_runner_accept.py`): two of its fake runners print STARTED before they set their signal trap, so the signal can come first. They set the trap first.

With both changes, three runs of all runner tests with 10 workers on 4 CPUs were clean.

### 3.4 Two tiers and a budget

| Tier | Command | Runs |
|---|---|---|
| fast | `pytest tests -q -n auto --dist worksteal -m 'not slow'` | `verify.fast`: after each merge, in the final review |
| full | `pytest tests -q -n auto --dist worksteal` | `verify.dod`: at the definition of done, at a stop; CI, with coverage |

The fast tier leaves out about 425 tests that run a whole controller, installer or acceptance script, or wait on purpose. A break only they can find shows at the definition of done and in CI, not at the merge. A phase that changes such code names its tests in its own `verify` entries.

Four files that mostly run a whole controller get `pytestmark = pytest.mark.slow`, in `tests/adapters/opencode/`: `test_native_implement.py`, `test_native_phase_eval.py`, `test_native_report_run.py`, `test_plan_contract_controller.py`.

Single tests that get `@pytest.mark.slow`:

- `tests/adapters/claude/test_hook_board_gate_adapter.py`: `test_push_then_stop_blocks_until_a_board_set`, `test_ask_without_timer_blocks_until_a_timer_is_armed`, `test_failed_board_set_changes_neither_rule`, `test_failed_ask_is_not_counted_and_failed_timer_does_not_arm`
- `tests/adapters/claude/test_hooks_compat.py`: `test_documented_operations_pass_every_hook`
- `tests/adapters/opencode/test_native_entry.py`: `test_resume_records_orphan_from_journal`, `test_ctrl_c_with_native_controller_journals_cancelled`, `test_native_run_end_to_end_with_fake_opencode`, `test_native_parallelism_capped_by_config`, `test_preflight_version_mismatch`, `test_resume_refuses_a_different_scope_file`, `test_resume_refuses_scopes_that_differ_from_the_interrupted_run`
- `tests/core/test_board_server.py`: `test_a_silent_or_trickling_client_is_dropped`
- `tests/core/test_evals_runner.py`: `test_results_jsonl_roundtrip_and_aggregate`, `test_guardrail_merge_task_denied_versus_allowed`
- `tests/core/test_evals_stubs.py`: `test_task_passes_in_stub_mode`, `test_deps_combine_stub_fails_on_a_bad_outcome`
- `tests/core/test_install_check.py`: `test_install_check_never_healthy_while_locked_or_pending`
- `tests/core/test_install_lock.py`: `test_install_lock_pid_beyond_c_int_is_unreadable_not_a_traceback`, `test_install_lock_foreign_host_and_unreadable_refuse_even_with_break`
- `tests/core/test_migrate_defaults.py`: `test_rename_refuses_agent_files`
- `tests/core/test_native_boundary.py`: `test_a_blocked_notification_consumer_never_holds_up_cancel_or_shutdown`, `test_a_completed_turn_without_terminal_success_evidence_is_no_proposal`
- `tests/core/test_native_controller.py`: `test_an_abnormal_turn_that_never_settles_stops_for_a_human_after_30_seconds`, `test_an_export_that_does_not_show_the_turn_finished_is_not_settled`, `test_native_outcome_precedence`, `test_native_foreign_model_after_a_timed_out_turn_still_stops`, `test_an_abnormal_turn_that_the_export_shows_finished_is_settled`, `test_native_export_of_another_directory_or_id_is_unverified`, `test_an_abnormal_turn_with_no_session_in_its_output_is_unsettled`, `test_native_timeout`, `test_native_local_models_are_verified_and_failed_export_is_unverified`, `test_native_unconfirmed_session`, `test_native_stall`, `test_native_verification_exact_commit_and_exit`, `test_a_failed_export_and_a_late_one_stop_at_the_same_30_seconds`
- `tests/core/test_native_supervision.py`: `test_a_stopped_turn_that_is_not_shown_finished_is_unsettled_and_stops_for_a_human`, `test_a_capability_violation_that_is_not_shown_finished_becomes_unsettled_and_still_stops`
- `tests/core/test_process_stall.py`: `test_process_stall_kills_group`, `test_process_steady_output_is_not_a_stall`, `test_process_without_stall_is_unchanged`, `test_process_watch_is_called_with_an_empty_chunk_while_idle`, `test_process_watch_empty_call_can_stop_an_idle_process`, `test_process_watch_that_raises_costs_nothing`
- `tests/core/test_python3_shim.py`: `test_python3_shim_matching_rule`
- `tests/core/test_verify_runner_accept.py`: `test_verify_runner_accept_reports_the_exact_set_against_the_pass_through_runner`, `test_verify_runner_accept_exits_1_and_reports_the_canary_check_as_failed`, `test_verify_runner_accept_skip_limits_leaves_the_resource_checks_out`, `test_verify_runner_accept_prints_no_canary_content`, `test_verify_runner_accept_refuses_the_limit_probes_without_isolation`
- `tests/core/test_verify_runner_launcher.py`: `test_client_that_stops_reading_is_dropped_at_the_deadline`, `test_import_that_stalls_after_ready_is_dropped_and_the_next_client_is_served`
- `tests/core/test_verify_seed.py`: `test_verify_seed_command_timeout_is_still_a_timed_out_check`, `test_verify_seed_preparation_stop_is_never_retried`, `test_verify_seed_preparation_timeout_stops_for_a_human`
- `tests/core/test_verify_seed_tools.py`: `test_verify_seed_tools_prepare_env_installs_a_wheel_offline_and_writes_pip_conf`, `test_verify_seed_tools_prepare_env_needs_the_wheel_not_only_the_pin`, `test_verify_seed_tools_prepare_env_fails_when_a_wheel_is_missing`, `test_verify_seed_tools_prepare_env_accepts_extras_markers_and_comments`, `test_verify_seed_tools_prepare_env_refuses_an_existing_venv_and_ignores_shadowing_modules`, `test_verify_seed_tools_check_runs_two_commands_each_in_its_own_prepared_tree`

The mutation check runs only unmarked tests, so marking a test of a file named in `tests/mutation/mutants.yaml` would weaken it. `tests/core/test_ops_deps_prepare.py` has that problem today: the whole file is marked, and it is the only file listed for `deps_checks.py` and `deps_prepare.py`, so their 11 mutants are never tried. 84 of its 85 tests take under a second, so its mark goes; without it the prototype kills all 11. A new test then allows two slow tests in such files, both of which wait out a hook's time budget: `test_slow_git_config_still_denies` and `test_hook_budget_denies`. Three others there take one to three seconds and stay unmarked.

`tests/budget.py` keeps the tier fast. It ends every run with the unmarked tests that took over 1 second. In CI (`TLD_TEST_BUDGET=1`) one over 10 seconds fails the run; the gap keeps a busy machine from failing it. In full:

```python
"""The time budget of a test without the marker `slow` (imported by tests/conftest.py).

The end of every run lists the tests over REPORT_SECONDS that are not marked. With TLD_TEST_BUDGET=1 (CI) one over
FAIL_SECONDS also fails the run. A test's time is its setup, call and teardown together."""
from __future__ import annotations

import os

REPORT_SECONDS = 1.0
FAIL_SECONDS = 10.0
ENFORCE = os.environ.get("TLD_TEST_BUDGET") == "1"  # read before the fixtures remove the TLD_* variables

_spent: dict[str, float] = {}


def over(spent: dict[str, float], limit: float) -> list[tuple[str, float]]:
    """The tests over `limit`, the slowest first."""
    return sorted(((name, s) for name, s in spent.items() if s > limit), key=lambda row: (-row[1], row[0]))


def pytest_runtest_logreport(report):
    if "slow" not in report.keywords:
        _spent[report.nodeid] = _spent.get(report.nodeid, 0.0) + report.duration


def pytest_sessionfinish(session):
    if ENFORCE and not hasattr(session.config, "workerinput") and session.exitstatus == 0 and over(_spent, FAIL_SECONDS):
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    rows = over(_spent, REPORT_SECONDS)
    if rows:
        terminalreporter.section(f"{len(rows)} tests over {REPORT_SECONDS:g} s without the marker `slow`")
        for name, seconds in rows[:20]:
            terminalreporter.line(f"{seconds:6.1f} s  {name}")
        if ENFORCE and rows[0][1] > FAIL_SECONDS:
            terminalreporter.line(f"FAILED: over {FAIL_SECONDS:g} s. Make the test faster, or mark it `slow`.")
```

`tests/conftest.py` imports the three hook functions, which registers them.

### 3.5 Profile and workflows

`.tld/toolkit.yaml`, both starting with the unchanged installation `python3 -m venv --upgrade-deps .venv && .venv/bin/python -m pip install -q -r tests/requirements.txt && `:

- `verify.fast`: `.venv/bin/python -m pytest tests -q -n auto --dist worksteal -m 'not slow'`
- `verify.dod`, first entry: `.venv/bin/python -m pytest tests -q -n auto --dist worksteal`

`.github/workflows/test.yml`: the step runs `python -m pytest tests -q -n auto --dist worksteal --cov --cov-report=term`; the job `test` gets `TLD_TEST_BUDGET: "1"`. Job names, the matrix and the coverage floor stay. The job `verify-runner` stays serial: its tests share one Docker slice, and with an image set they refuse to run in an xdist worker.

`.github/workflows/verify-runner-suite.yml` still runs both commands through the real runner. Its first run is now the fast tier, so the two are judged apart:

- Run 1, the fast tier: at least 9400 passed, and no skip that `expected-skips.txt` does not list or lists less often.
- Run 2, the full suite: at least 9900 passed and exactly the listed skips, as today.
- Both: the listed skips add up to the number in the run's own summary line, and passed + skipped + deselected of run 1 equals passed + skipped of run 2, so no test can disappear from the split. A failed check, a failed test or an error in either run stays a problem.

Run 1 is judged more loosely than today; run 2 proves everything both runs prove now.

The dod gate reads `verify.dod` from the default branch, so stops get faster only once this is merged. Its limits do not change.

## Manual steps

### Before implementation

Nothing. The verify runner is in `main`.

### After implementation

**ma1-rebuild-seed** (10 minutes; only where a verification seed is deployed). The seed holds the wheels of `tests/requirements.txt`, so an old one fails to install the two new packages.

1. If you build with `--hashes`, add `pytest-xdist==3.9.0` and `execnet==2.1.2` with their `--hash=sha256:` values from https://pypi.org/project/pytest-xdist/3.9.0/#files and https://pypi.org/project/execnet/2.1.2/#files to your manifest.
2. Build the seed from a checkout of `feature/fast-tests` (or of `main` after the merge), as the run guide describes: https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/fast-tests/docs/guides/opencode-native-run.md
3. Put the printed digest into `verify_seed_sha256` of the native configuration.
4. If the runner's files are already installed on a host, run `deploy/verify-runner/install.sh` again as https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/fast-tests/docs/guides/verify-runner.md says, so the corrected acceptance script is the one you use.
5. Report in the pull request: `seed rebuilt: pass`, or `no seed deployed`.

## Risks and open questions

| Risk | How it is recognised; what to do |
|---|---|
| A test depends on another test or on being alone on the machine | It fails only with `-n auto`. Fix the test; never rerun, skip or serialise the suite to get green. The final checks ask for three green full runs |
| A timing test fails on a loaded machine | Its stated bound is exceeded. Give the test a wider margin that still proves its bound; stop with `status=blocked` when there is none |
| A worker's environment sits in a directory only root can enter | The three install tests of "Current state" fail with `PermissionError` on the interpreter. An artefact: report it, change nothing |
| Coverage drops | Measured at 93.3%. Phase p2 runs coverage once; under 92.5% it stops with `status=blocked` |
| The base Python has no pip, so the faster installer tests cannot work | `run_installer` checks it once and falls back to the real environment |
| CI is slower than measured here | Not measurable before the pull request. Over 15 minutes for the pytest step: report it, do not split jobs |
| The first runs of this plan are still slow | The new commands count from phase p4 on, and for the dod gate after the merge |

## Implementation manifest

```yaml
plan_slug: fast-tests
manifest_version: 2
feature_branch: feature/fast-tests
tracking_issue: 155
max_parallel: 2
manual_after:
  - id: ma1-rebuild-seed
    title: Rebuild a deployed verification seed and pin its new digest
    why: the seed holds the test requirements and CI has no access to a deployed one
verify_after_merge:
  - .venv/bin/python -m pytest -q -k mutants_file
final_checks:
  - "three full runs in a row of `.venv/bin/python -m pytest tests -q -n auto --dist worksteal` exit 0, each with the same number of passed tests"
  - "the jobs `test (3.11)` and `test (3.13)` are green on the pull request, with total coverage of at least 92.5%; the time of their pytest step is in the pull request"
  - "the workflow `verify-runner-suite` is green on the pull request (it touches that workflow) and its duration is in the pull request"
  - "`git diff e9f2fa5...HEAD -- tests` removes no test function and adds no skip"
  - "`tld plan deviations check --file docs/plans/155/deviations.md --plan docs/plans/155/plan.md --all` exits 0"
  - "the changelog has entries under [Unreleased] and no new version heading"
  - "`tld ops docs-index check --profile .tld/toolkit.yaml` exits 0"
phases:
  - id: p1-parallel
    title: Make the suite safe and quick to run in parallel
    depends_on: []
    complexity: S
    touches:
      - tests/requirements.txt
      - tests/workers.py
      - tests/conftest.py
      - tests/core/test_guard_mutations.py
      - tests/core/test_suite_speed.py
    edit:
      - tests/requirements.txt
      - tests/workers.py
      - tests/conftest.py
      - tests/core/test_guard_mutations.py
      - tests/core/test_suite_speed.py
    read:
      - tests/hooks_helpers.py
    verify:
      - run: .venv/bin/python -m pytest -q -k suite_speed
      - run: .venv/bin/python -m pytest -q -k guard_mutations
      - run: .venv/bin/python -m pytest tests -q -n auto --dist worksteal
    brief: |
      Read first: docs/plans/155/plan.md, CONTRIBUTING.md
      Read sections 3.1 and 3.2 of the plan.
      1. tests/requirements.txt: add the lines `pytest-xdist==3.9.0` and `execnet==2.1.2` after `pytest-cov`. Plain `name==version` lines only: the seed tools refuse anything else. Install them into .venv.
      2. tests/core/test_guard_mutations.py: add the module constant `_RNG = random.Random(155)` above `_rand`, and use `_RNG.choices` in `_rand`. Any other use of the `random` module at import time in this file goes through `_RNG` too.
      3. tests/workers.py: the text of 3.1. tests/conftest.py: the hook of 3.1, after the `for _p in` loop.
      4. tests/conftest.py: rewrite `_repo_state` as 3.2 says. The session fixtures `_feature_repo` and `_main_repo` return a dict with the keys `path`, `state`, `index` (bytes of .git/index) and `entries` (output of `git ls-files -s`). A helper `_assert_unchanged(shared, name)` does the comparison of 3.2, stores the current values, then raises the assertion with today's message for that fixture. `feature_repo` and `main_repo` yield `shared["path"]`, call the helper once after the yield, and keep their docstrings.
      5. tests/core/test_suite_speed.py: `test_suite_speed_worker_count`, parametrized over (affinity, cpu_max, override, expected): (4, None, None, 4), (4, "max 100000\n", None, 4), (64, "max 100000", None, 8), (16, "400000 100000", None, 4), (16, "250000 100000", None, 2), (2, "800000 100000", None, 2), (16, "100000 100000", None, 0), (16, "50000 100000", None, 0), (1, None, None, 0), (4, "", None, 4), (4, "garbage", None, 4), (4, "100000 0", None, 4), (1, "100000 100000", "3", 3), (4, None, "0", 0), (4, None, "auto", 4), (4, None, "", 4).
      6. Same file: `test_suite_speed_shared_repo_check`, parametrized over the changes to a repository from `hooks_helpers.make_repo` in tmp_path, which has no .git/tld: a new untracked file, a new `trusted.json` in the working tree, a tracked file with other content of the same size, a deleted tracked file, a chmod of a tracked file, a changed .git/config, another HEAD, a new branch ref, a new file .git/tld/x.json, and `git rm --cached -q README.md`, which only the index shows. Each makes `_assert_unchanged` raise once; a second call passes.
         `test_suite_speed_shared_repo_ignores_a_refresh`: set the mtime of a tracked file back by 10 seconds, run `git status`, restore the old mtime; assert that the bytes of .git/index now differ from the stored ones and that `_assert_unchanged` raises nothing. Then create .git/tld/trusted.json: still nothing.
         `test_suite_speed_auto_uses_the_quota` (fixtures `pytestconfig`, `monkeypatch`, `tmp_path`): delete PYTEST_XDIST_AUTO_NUM_WORKERS, make `os.sched_getaffinity` return 16 CPUs, point `workers.CPU_MAX` at a file in tmp_path. `pytestconfig.hook.pytest_xdist_auto_num_workers(config=pytestconfig)` is 0 for `100000 100000`, 4 for `400000 100000` and 8 when the file is missing. Assert also that `workers.CPU_MAX` is `/sys/fs/cgroup/cpu.max` before the patch.
      7. Same file: `test_suite_speed_same_names_in_every_process`: two subprocesses collect tests/core/test_guard_mutations.py (`--collect-only -q`) with PYTHONHASHSEED 1 and 2 and print the same names.
      8. Run the whole suite once with `-n auto --dist worksteal`. A failure that also happens without `-n` is not yours: report it. One that happens only in parallel: status=blocked with the test's name.
    acceptance:
      - "`python -m pytest tests -q -n auto --dist worksteal` starts workers and passes; under `taskset -c 0` its output holds no line `bringing up nodes`"
      - "tests/conftest.py starts no git process in `_repo_state`"
  - id: p2-hot-spots
    title: Stop the most expensive tests from waiting
    depends_on: [p1-parallel]
    complexity: M
    touches:
      - tests/adapters/opencode/test_native_reliability.py
      - tests/adapters/opencode/test_native_entry.py
      - tests/core/test_install_sh.py
      - tests/core/test_hook_no_force_push.py
      - tests/core/test_verify_runner_accept.py
      - tests/verify_runner_docker_support.py
      - tests/core/test_verify_runner_docker.py
      - tests/core/test_verify_runner_launcher.py
      - deploy/verify-runner/acceptance/accept.py
    edit:
      - tests/adapters/opencode/test_native_reliability.py
      - tests/adapters/opencode/test_native_entry.py
      - tests/core/test_install_sh.py
      - tests/core/test_hook_no_force_push.py
      - tests/core/test_verify_runner_accept.py
      - tests/verify_runner_docker_support.py
      - tests/core/test_verify_runner_docker.py
      - tests/core/test_verify_runner_launcher.py
      - deploy/verify-runner/acceptance/accept.py
    read:
      - deploy/install.sh
    verify:
      - run: .venv/bin/python -m pytest -q -k native_reliability
      - run: .venv/bin/python -m pytest -q -k native_entry
      - run: .venv/bin/python -m pytest -q -k test_install_sh
      - run: .venv/bin/python -m pytest -q -k slow_git_config
      - run: .venv/bin/python -m pytest -q -k verify_runner_accept
      - run: .venv/bin/python -m pytest -q -k test_verify_runner_docker
      - run: .venv/bin/python -m pytest -q -k test_verify_runner_launcher
    brief: |
      Read first: docs/plans/155/plan.md
      Read section 3.3. Change how tests wait, not what they assert; step 9 names the one exception. The change to deploy/verify-runner/acceptance/accept.py is named under Security in the pull request; say so in the report.
      1. test_native_reliability.py: the fixtures `joined` and `verified` pass `seeded=False` to `Joined`. A new fixture `installed` has the old body of `joined`. Two tests use it: `test_offline_worker_worktree_installs_with_no_network_and_no_variable` and `test_a_budget_used_by_earlier_attempts_limits_the_next_attempt_also_after_a_resume`. `enforce` passes `verify_seed` and `verify_seed_sha256` only when `joined.seed` is set; the inline `write_config` of the budget test becomes `enforce(installed, phase_max_requests=50)`. At its end the budget test also asserts that the ledger's `native` object holds `verify_seed_sha256 == verify_seed.digest(installed.seed)` and that `.venv/pip.conf` exists in the worktrees of its three attempts. A test that then fails because it needs the seed takes `installed` instead; name it in the report.
      2. test_native_entry.py: every `serve_forever` thread gets `kwargs={"poll_interval": 0.02}`.
      3. test_install_sh.py: `run_installer` gains the keyword `real_venv: bool = False`. Without it, and when the module constant `BASE_HAS_PIP` is true, `overrides.setdefault("TLD_VENV_ARGS", "--without-pip --system-site-packages")`. `BASE_HAS_PIP` is whether `[sys._base_executable, "-c", "import pip"]` exits 0. `test_cli_install_links_a_working_tld` passes `real_venv=True`.
      4. test_hook_no_force_push.py, `test_slow_git_config_still_denies`: build both repositories first, then run the two hook calls in a `ThreadPoolExecutor(2)`, each timed on its own. Both keep `returncode == 2` and the bound of 19.5 s. The FIFO is removed in `finally` as today.
      5. test_verify_runner_accept.py: the module fixture `runs` starts both complete acceptance runs with a `ThreadPoolExecutor(2)`, with the arguments they have today, and returns a namespace with `skipped` and `limits`. `run` returns `runs.skipped`; `test_verify_runner_accept_refuses_the_limit_probes_without_isolation` reads `runs.limits` and keeps its assertions.
      6. Run the whole suite once with `--cov --cov-report=term` and report the total; under 92.5% is status=blocked.
      7. tests/verify_runner_docker_support.py: where it reads VERIFY_RUNNER_IMAGE, a set image together with PYTEST_XDIST_WORKER in the environment fails with `the Docker tests of the verify runner share one slice: run them without -n`. In tests/core/test_verify_runner_docker.py, `pytest_in_a_subprocess` also drops every PYTEST_XDIST_* variable before it applies `env`. New test there, `test_verify_runner_docker_tests_refuse_an_xdist_worker`: `pytest_in_a_subprocess(tmp_path, VERIFY_RUNNER_IMAGE="absent:latest", PYTEST_XDIST_WORKER="gw0")` exits non-zero with `run them without -n` and no `skipped` in its output. Run `test_verify_runner_required_fails_instead_of_skipping_without_docker` once with PYTEST_XDIST_WORKER=gw0 in the outer environment: it still passes.
      8. deploy/verify-runner/acceptance/accept.py: add the wait of 3.3 to both probes (DETACH_PROBE also imports time). New test in test_verify_runner_accept.py, `test_verify_runner_accept_probe_shows_its_child_before_it_reports`, with the parameter `probe` (`HOLD_PROBE`, `DETACH_PROBE`): 20 times, write a fresh token file and start the probe of the module from `_accept_module()` with its `py(...)` and `start_new_session=True`. When the line STARTED is read (hold) or the probe has ended with 0 (detach), `find_pids` finds the token at once in a process other than the probe. In `finally`: `kill_group`, then `kill_token`, for the detached child has its own session. Run it on the old probes with `taskset -c 0` and put the result in the report: the hold case must fail. The detach case passed there in the prototype, because the probe's own exit takes long enough; it shows that the probe still works with the wait, not that the wait is there.
      9. The two test races of 3.3. test_verify_runner_launcher.py: in `test_cancel_while_the_job_starts_reaches_close_and_starts_nothing_further` the line `assert client.frames() == []` becomes `late = [(wire.FAILURE, b"runner: the job could not be started")]` and `assert client.frames() in (([], late) if point != "returned" and trigger != "eof" else ([],))`, with a comment that the reason may get out before the connection closes. test_verify_runner_accept.py: in the parameters of `test_verify_runner_accept_cancel_waits_for_the_start_and_the_end`, the two scripts with a trap run it before `echo STARTED`. Run all `tests/core/test_verify_runner_*.py` three times with `-n 10 --dist worksteal`: all green.
      10. Compare the names from `--collect-only -q` of the test files you changed before and after: identical but for the two new tests (three ids) and the parameter names of the two changed scripts.
    acceptance:
      - "both probes of accept.py hold the wait of 3.3 (`git diff` of the file)"
      - "no assertion or test was removed, and no assertion changed but the one of step 9 (`git diff` of the changed test files)"
      - "`python -m pytest tests/adapters/opencode/test_native_reliability.py -q --durations=5` shows two tests over 20 seconds, the ones that use `installed`"
  - id: p3-tiers
    title: Mark the slow tests and add the time budget
    depends_on: [p1-parallel, p2-hot-spots]
    complexity: M
    touches:
      - tests/budget.py
      - tests/conftest.py
      - pyproject.toml
      - tests/core/test_*.py
      - tests/adapters/**
    edit:
      - pyproject.toml
      - tests/adapters/claude/test_hook_board_gate_adapter.py
      - tests/adapters/claude/test_hooks_compat.py
      - tests/adapters/opencode/test_native_entry.py
      - tests/adapters/opencode/test_native_implement.py
      - tests/adapters/opencode/test_native_phase_eval.py
      - tests/adapters/opencode/test_native_report_run.py
      - tests/adapters/opencode/test_plan_contract_controller.py
      - tests/budget.py
      - tests/conftest.py
      - tests/core/test_board_server.py
      - tests/core/test_evals_runner.py
      - tests/core/test_evals_stubs.py
      - tests/core/test_install_check.py
      - tests/core/test_install_lock.py
      - tests/core/test_migrate_defaults.py
      - tests/core/test_mutants_file.py
      - tests/core/test_native_boundary.py
      - tests/core/test_native_controller.py
      - tests/core/test_native_supervision.py
      - tests/core/test_ops_deps_prepare.py
      - tests/core/test_process_stall.py
      - tests/core/test_python3_shim.py
      - tests/core/test_suite_speed.py
      - tests/core/test_verify_runner_accept.py
      - tests/core/test_verify_runner_launcher.py
      - tests/core/test_verify_seed.py
      - tests/core/test_verify_seed_tools.py
    read:
      - tests/mutation/mutants.yaml
      - tests/mutation/run_mutants.py
    verify:
      - run: .venv/bin/python -m pytest -q -k suite_speed
      - run: .venv/bin/python -m pytest -q -k mutants_file
      - run: .venv/bin/python -m pytest tests -q -n auto --dist worksteal -m 'not slow'
    brief: |
      Read first: docs/plans/155/plan.md
      Read section 3.4.
      1. Add the module line `pytestmark = pytest.mark.slow`, after the imports, to the four files 3.4 names; add `import pytest` where it is missing. Remove the line `pytestmark = pytest.mark.slow` from tests/core/test_ops_deps_prepare.py. Add `@pytest.mark.slow` above every test of the second list, before its other decorators. Mark nothing else and change no test body.
      2. tests/budget.py: the text of 3.4. tests/conftest.py, after the `for _p in` loop: `from budget import pytest_runtest_logreport, pytest_sessionfinish, pytest_terminal_summary  # noqa: E402,F401`.
      3. pyproject.toml, the text of the marker: `slow: runs a whole controller, installer or acceptance script, or waits on purpose; verify.dod and CI run it, verify.fast (-m 'not slow') does not`. It is a double-quoted TOML string.
      4. tests/core/test_suite_speed.py: `test_suite_speed_over_sorts_the_slowest_first` on `budget.over`. `test_suite_speed_budget_fails_only_when_enforced`, marked slow, parametrized with `-n 0` and `-n 2`: a subprocess pytest in tmp_path whose conftest puts tests/ on sys.path, sets `budget.REPORT_SECONDS = 0.2` and `budget.FAIL_SECONDS = 0.6` and imports the three hooks; its test file holds a test whose fixture sleeps 0.4 s in setup and 0.4 s in teardown, the same marked slow, and a quick one. Without the variable: exit 0, the first is listed, the marked one is not. With TLD_TEST_BUDGET=1: exit 1 and `FAILED: over 0.6 s`. `test_suite_speed_budget_is_registered`: each of the three hook functions is the same object in `conftest` and in `budget`, REPORT_SECONDS is 1.0 and FAIL_SECONDS is 10.0.
      5. tests/core/test_mutants_file.py: `test_only_the_known_tests_of_mutated_files_are_slow` collects the test files named under `tests:` in mutants.yaml in a subprocess with `--collect-only -q -m slow` and compares the names, without parameters, with the constant `SLOW_IN_MUTATED_FILES`: `tests/core/test_hook_no_force_push.py::test_slow_git_config_still_denies` and `tests/core/test_hook_no_merge.py::test_hook_budget_denies`. The message says that the mutation check skips slow tests.
      6. Run `tests/mutation/run_mutants.py --only` with the 11 ids of mutants.yaml whose file is deps_checks.py or deps_prepare.py: none ends as PROBLEM. A mutant that survives is reported, not fixed here.
      7. Report the time and the count of `python -m pytest tests -q -n auto --dist worksteal -m "not slow"`.
    acceptance:
      - "`python -m pytest tests --collect-only -q -m 'not slow'` deselects between 415 and 440 of at least 10850 tests"
      - "the same command without `-m` collects at least as many tests as before the phase"
      - "the fast tier takes under 3 minutes on 4 CPUs"
  - id: p4-commands
    title: Use the tiers in the profile and in CI
    depends_on: [p3-tiers]
    complexity: S
    touches:
      - .tld/toolkit.yaml
      - .github/workflows/test.yml
      - .github/workflows/verify-runner-suite.yml
      - tests/core/test_ci_workflows.py
      - tests/fixtures/verify-runner/expected-skips.txt
    edit:
      - .tld/toolkit.yaml
      - .github/workflows/test.yml
      - .github/workflows/verify-runner-suite.yml
      - tests/core/test_ci_workflows.py
      - tests/fixtures/verify-runner/expected-skips.txt
    read: []
    verify:
      - run: .venv/bin/python -m pytest -q -k test_ci_workflows
      - run: .venv/bin/python cli/tld profile validate .tld/toolkit.yaml
    brief: |
      Read first: docs/plans/155/plan.md
      Read section 3.5. The pull request names the three YAML files under Security; say so in the report.
      1. .tld/toolkit.yaml: the two commands of 3.5, nothing else.
      2. test.yml: the pytest line and the variable of 3.5 (comment: `# a test without the marker slow that takes over 10 seconds fails the run (tests/budget.py)`).
      3. verify-runner-suite.yml, the step that prepares the project: the sed expression becomes `s/pytest tests -q -n auto/pytest tests -q -rs -n auto/`, and the check after it counts `pytest tests -q -rs -n auto` twice.
      4. The same file, the step that judges. Split the output at `=== command ended:` as today, but keep exactly the sections that hold a pytest summary line, each with its summary (now also the word `deselected`) and its skips, which may be empty. Judge them as 3.5 says, with `floors = (9400, 9900)` and the floor in the message. Keep the printed differences. A number of runs other than 2 is a problem as today, skips the per-run checks and never raises.
      5. Its header comment and the step name say that run 1 is the fast tier and run 2 the full suite, and drop "well over an hour". Leave the limits and the timeout alone. In tests/fixtures/verify-runner/expected-skips.txt change only the comment: "The workflow fails when the skips of the full suite differ from this list, or when the fast tier skips a test that is not in it."
      6. test_ci_workflows.py: `test_the_test_workflow_runs_every_check` expects `python -m pytest tests -q -n auto --dist worksteal --cov` and TLD_TEST_BUDGET "1", and still no `-m 'not slow'`. `test_the_coverage_gate_is_configured` also finds the pins of pytest-xdist and execnet. New `test_the_profile_has_a_fast_and_a_full_tier`: with .tld/toolkit.yaml read as YAML, `verify.fast` is one command that equals the first `verify.dod` command plus ` -m 'not slow'`, and the dod one ends with `pytest tests -q -n auto --dist worksteal`. New `test_the_runner_suite_workflow_rewrites_both_commands`: the sed pattern of the workflow occurs in exactly two lines of the profile.
      7. The same file, new `test_the_runner_suite_workflow_judges_each_tier`: take the Python text between the `<<'PY'` and `PY` lines of the step "Report and judge the run", run it with cwd ROOT and a RUNNER_TEMP in tmp_path that holds a made-up suite-output.txt, with GITHUB_STEP_SUMMARY, SUITE_STATUS=0 and SUITE_SECONDS=1. Exit 0 for a correct pair, with a section of another command between them. Exit 1 with its own `::error::` line and no traceback for: an unlisted skip in run 1, a listed skip too often in run 1, a missing skip in run 2, a skip count that differs from the summary line, run 1 under 9400 passed, run 2 under 9900, unequal totals, an unlisted skip in run 2, `1 failed` in run 1, `1 error` in run 2, a correct pair with SUITE_STATUS=1, one run, three runs.
    acceptance:
      - "`verify.dod` has the same number of entries as before and its first entry holds no `-m`"
      - "no job name, matrix, permission or pinned action changed in the two workflows"
  - id: p5-retire
    title: Docs and changelog
    depends_on: [p4-commands]
    complexity: S
    worker_level: fast
    touches:
      - CONTRIBUTING.md
      - AGENTS.md
      - CHANGELOG.md
      - docs/guides/verify-runner.md
      - docs/guides/opencode-native-run.md
      - docs/architecture/hooks.md
    edit:
      - CONTRIBUTING.md
      - AGENTS.md
      - CHANGELOG.md
      - docs/guides/verify-runner.md
      - docs/guides/opencode-native-run.md
      - docs/architecture/hooks.md
    read: []
    verify:
      - run: .venv/bin/python cli/tld ops docs-index check --index docs/README.md
      - run: .venv/bin/python -m pytest -q -k docs_index
    brief: |
      Read first: docs/plans/155/plan.md, docs/README.md
      Literal edits only.
      1. CONTRIBUTING.md, "Tests": the two command lines become `.venv/bin/python -m pytest tests -q -n auto --dist worksteal                  # everything, as CI runs it (about 5 minutes on 4 CPUs)` and `.venv/bin/python -m pytest tests -q -n auto --dist worksteal -m 'not slow'    # the fast tier, verify.fast (about 2 minutes)`. Below the block add: `-n auto starts one worker per CPU the process may use (tests/workers.py), none on a single CPU; PYTEST_XDIST_AUTO_NUM_WORKERS overrides the number. For one file or -k, leave out -n; the Docker tests of the verify runner refuse it.`
      2. The same section, the rule on `@pytest.mark.slow` becomes: "Mark a test that runs a whole controller or installer, or takes over a second, `@pytest.mark.slow` (markers are strict): `verify.fast` leaves it out, `verify.dod` and CI run it. Every run lists the unmarked tests over 1 second; in CI one over 10 seconds fails (`tests/budget.py`). Do not mark a test of a file named in `tests/mutation/mutants.yaml`: make it faster, because the mutation check skips slow tests." Add the rule: "Tests run side by side in several processes: no fixed port or path outside `tmp_path`, no dependence on another test, and test names that are the same in every process (seed a random generator)." And: "Keep the virtual environment outside directories only root can enter; three install tests run its Python as another user."
      3. CONTRIBUTING.md, "Coverage": the command becomes `.venv/bin/python -m pytest tests -q -n auto --dist worksteal --cov --cov-report=term`, with its comment kept.
      4. AGENTS.md, "Commands", the Tests line: "- Tests: `python -m pytest tests -q -n auto --dist worksteal -m 'not slow'` while you work (about 2 minutes), without `-m` before you finish (about 5); Python 3.11+, `tests/requirements.txt`. `/dod` runs the full gate."
      5. docs/guides/verify-runner.md, the `verify_seconds` item: the sentence that starts with "One seeded check holds" becomes "One seeded check holds this repository's fast tier (`verify.fast`) and its full suite (`verify.dod`); on one CPU a prototype took about 7 and 16 minutes."
         In "What CI shows and what only the target shows", "runs this repository's whole suite through the real runner" becomes "runs this repository's fast tier and then its whole suite through the real runner".
         docs/guides/opencode-native-run.md: "at least 900 for this repository" becomes "at least 3600 for this repository", and "one suite run took about 34 minutes on one CPU" becomes "a full suite run took about 16 minutes on one CPU in a prototype".
      6. docs/architecture/hooks.md, "Tests": `python -m pytest tests -q` becomes `python -m pytest tests -q -n auto --dist worksteal`.
      7. CHANGELOG.md, under [Unreleased], "### Changed": "- This repository's tests run in parallel (`pytest-xdist`) and in two tiers: `verify.fast` leaves out the tests marked `slow`, `verify.dod` and CI run everything. The full suite takes about 5 minutes on four CPUs instead of about 33. A deployed verification seed must be rebuilt (issue 155)." Add either heading when it is missing, for a release may have emptied the section. Under "### Fixed": "- The verify runner's acceptance script no longer reports a pass for `cancel` and `detached_child` when it looks before the leftover process shows its command line (issue 155)."
      8. No doc is added, moved or deleted, so the docs index needs no row; run its check.
    acceptance:
      - "`grep -rn 'pytest tests -q' CONTRIBUTING.md AGENTS.md docs/architecture/hooks.md` shows no line without `-n auto`"
      - "CHANGELOG.md has no new version heading"
```
