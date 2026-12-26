"""What this repository's CI promises (CONTRIBUTING.md): the matrix, the coverage gate, the browser tests failing
instead of skipping, the checks after pytest, the stub evals, and pinned actions with read-only permissions."""
import os
import re
import subprocess
import sys

import pytest
import yaml
from conftest import ROOT

WORKFLOWS = ROOT / ".github" / "workflows"


def load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def steps(doc, job):
    return [s.get("run", "") for s in doc["jobs"][job]["steps"]]


BUILD_PERMISSIONS = {"contents": "read", "checks": "read", "packages": "write"}
PUBLISH_PERMISSIONS = {"contents": "read", "packages": "write"}
RELEASE_WORKFLOW = "release.yml"


def permission_problems(doc, workflow: str) -> list[str]:
    """Why a workflow breaks the permission rule: top-level `{contents: read}` everywhere; a job may add its own
    `permissions` only in one of two cases. (1) The job named `build` of release.yml, which has no `environment` (it
    runs without an approval and never sees the owner token) and exactly BUILD_PERMISSIONS. (2) Any job with
    `environment: tld-release` and exactly PUBLISH_PERMISSIONS (the release workflow's publish job). Everything else is
    rejected: other jobs, other workflows, other permission sets, any other environment. `workflow` is the file name."""
    problems = []
    if not isinstance(doc, dict):
        return ["the workflow is not a mapping"]
    if doc.get("permissions") != {"contents": "read"}:
        problems.append(f"top-level permissions are {doc.get('permissions')!r}, not {{contents: read}}")
    jobs = doc.get("jobs")
    for name, job in (jobs.items() if isinstance(jobs, dict) else []):
        if not isinstance(job, dict) or "permissions" not in job:
            continue
        perms = job["permissions"]
        if not isinstance(perms, dict):
            problems.append(f"job {name} permissions are {perms!r}, not a mapping")
            continue
        environment = job.get("environment")
        if environment is None and workflow == RELEASE_WORKFLOW and name == "build":
            if perms != BUILD_PERMISSIONS:
                problems.append(f"job build permissions {perms!r} are not {BUILD_PERMISSIONS}")
            continue
        if environment != "tld-release":
            problems.append(f"job {name} has permissions but not environment: tld-release "
                            f"(only the build job of {RELEASE_WORKFLOW} may have none)")
        elif perms != PUBLISH_PERMISSIONS:
            problems.append(f"job {name} permissions {perms!r} are not {PUBLISH_PERMISSIONS}")
    return problems


@pytest.mark.parametrize("name", sorted(p.name for p in WORKFLOWS.glob("*.yml")))
def test_actions_are_pinned_and_permissions_read_only(name):
    doc = load(name)
    assert permission_problems(doc, name) == []
    for job in doc["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


def job_doc(permissions, environment="tld-release", top=None, job_name="release"):
    job = {"runs-on": "ubuntu-latest", "permissions": permissions, "steps": []}
    if environment is not None:
        job["environment"] = environment
    return {"permissions": {"contents": "read"} if top is None else top, "jobs": {job_name: job}}


# (doc, workflow) pairs the rule rejects
BAD_CASES = [
    (job_doc(BUILD_PERMISSIONS, environment=None), "release.yml"),
    (job_doc(BUILD_PERMISSIONS, environment="other"), "release.yml"),
    (job_doc({"contents": "write"}), "release.yml"),
    (job_doc({"packages": "write", "issues": "write"}), "release.yml"),
    (job_doc(PUBLISH_PERMISSIONS, top="write-all"), "release.yml"),
    (job_doc("write-all"), "release.yml"),
    (job_doc(PUBLISH_PERMISSIONS, top={"contents": "read", "packages": "write"}), "release.yml"),
    ({"jobs": {"release": {"runs-on": "ubuntu-latest", "steps": []}}}, "release.yml"),
    (job_doc(PUBLISH_PERMISSIONS, environment=None), "release.yml"),
    (job_doc({"packages": "write"}), "release.yml"),
    (job_doc({"contents": "read", "packages": "write", "id-token": "write"}), "release.yml"),
    # the build job of release.yml
    (job_doc(BUILD_PERMISSIONS, environment=None, job_name="build"), "test.yml"),
    (job_doc(BUILD_PERMISSIONS, environment=None, job_name="build"), "mutation.yml"),
    (job_doc({"packages": "write"}, environment=None, job_name="build"), "release.yml"),
    (job_doc({"contents": "read", "packages": "write"}, environment=None, job_name="build"), "release.yml"),
    (job_doc({**BUILD_PERMISSIONS, "id-token": "write"}, environment=None, job_name="build"), "release.yml"),
    (job_doc({**BUILD_PERMISSIONS, "checks": "write"}, environment=None, job_name="build"), "release.yml"),
    (job_doc(BUILD_PERMISSIONS, environment="other", job_name="build"), "release.yml"),
    (job_doc(BUILD_PERMISSIONS, environment="tld-release", job_name="build"), "release.yml"),
    (job_doc(BUILD_PERMISSIONS, environment=None, job_name="publish"), "release.yml"),
    (job_doc(BUILD_PERMISSIONS, environment="", job_name="build"), "release.yml"),
    (job_doc(BUILD_PERMISSIONS, environment=False, job_name="build"), "release.yml"),
    (job_doc(BUILD_PERMISSIONS, environment=None, job_name="Build"), "release.yml"),
    (job_doc(BUILD_PERMISSIONS, environment=None, job_name="other"), "release.yml"),
    (job_doc(BUILD_PERMISSIONS, environment=None, top="write-all", job_name="build"), "release.yml"),
]
BAD_IDS = ["no-environment", "other-environment", "contents-write", "extra-write", "top-write-all", "job-write-all",
           "top-packages-write", "no-top-level", "publish-shape-without-environment", "packages-without-contents",
           "third-permission", "build-in-test-yml", "build-in-other-workflow", "build-packages-only",
           "build-without-checks", "build-extra-permission", "build-checks-write", "build-other-environment",
           "build-with-approval-and-build-permissions", "publish-job-with-build-permissions-no-environment",
           "build-empty-environment", "build-false-environment",
           "build-name-case", "other-job-with-build-permissions-no-environment", "build-top-write-all"]


@pytest.mark.parametrize("doc, workflow", BAD_CASES, ids=BAD_IDS)
def test_permission_rule_rejects(doc, workflow):
    assert permission_problems(doc, workflow)


def test_permission_rule_accepts_the_two_release_jobs():
    assert permission_problems(job_doc(BUILD_PERMISSIONS, environment=None, job_name="build"), "release.yml") == []
    assert permission_problems(job_doc(PUBLISH_PERMISSIONS, job_name="publish"), "release.yml") == []


def test_the_test_workflow_runs_every_check():
    doc = load("test.yml")
    job = doc["jobs"]["test"]
    assert job["strategy"]["matrix"]["python-version"] == ["3.11", "3.13"]
    assert job["env"]["TLD_REQUIRE_BROWSER"] == "1"
    run = "\n".join(steps(doc, "test"))
    assert "python -m pytest tests -q -n auto --dist worksteal --cov" in run and "-m 'not slow'" not in run
    assert job["env"]["TLD_TEST_BUDGET"] == "1"
    assert "claude plugin validate ." in run and re.search(r'CLAUDE_CODE_VERSION: "\d+\.\d+\.\d+"', (WORKFLOWS / "test.yml").read_text())
    assert re.search(r'PLAYWRIGHT_VERSION: "\d+\.\d+\.\d+"', (WORKFLOWS / "test.yml").read_text())
    assert "playwright\" install --with-deps chromium" in run or "playwright install --with-deps chromium" in run
    for check in ("cli/tld profile validate", "cli/tld plan validate-manifest", "cli/tld board validate-record",
                  "cli/tld ops repo-admin validate-policy", "cli/tld ops docs-index check",
                  "evals/run.py validate", "evals/run.py check-baseline", "--agent stub", "--require-pass"):
        assert check in run, check


def test_the_coverage_gate_is_configured():
    import tomllib
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["coverage"]
    assert cfg["run"]["branch"] is True and cfg["run"]["source_pkgs"] == ["tld"] and "subprocess" in cfg["run"]["patch"]
    assert 80 <= cfg["report"]["fail_under"] < 100
    req = (ROOT / "tests" / "requirements.txt").read_text()
    assert re.search(r"^pytest-cov==", req, re.M) and re.search(r"^coverage==", req, re.M)
    assert re.search(r"^pytest-xdist==", req, re.M) and re.search(r"^execnet==", req, re.M)


def test_the_mutation_workflow_is_weekly_and_on_demand():
    doc = load("mutation.yml")
    on = doc.get("on", doc.get(True))
    assert "workflow_dispatch" in on and on["schedule"]
    assert any("tests/mutation/run_mutants.py" in r for r in steps(doc, "mutation"))


PROFILE_PYTEST = "pytest tests -q -n auto --dist worksteal"


def profile_verify():
    return yaml.safe_load((ROOT / ".tld" / "toolkit.yaml").read_text())["verify"]


def test_the_profile_has_a_fast_and_a_full_tier():
    verify = profile_verify()
    assert len(verify["fast"]) == 1
    full = verify["dod"][0]
    assert verify["fast"][0] == full + " -m 'not slow'"
    assert full.endswith(PROFILE_PYTEST) and " -m " not in full.split("pytest tests")[1]


def test_the_runner_suite_workflow_adds_the_report_flags_without_editing_the_profile():
    """Tests read the profile, so an edited copy of it fails them inside the sandbox; `addopts` reaches both commands."""
    text = (WORKFLOWS / "verify-runner-suite.yml").read_text()
    pattern, replacement = re.search(r"sed -i 's/\^([^/]+)\$/([^/]+)/' ", text).groups()
    # inside the sandbox this test reads the edited file, so the line may already be the replacement
    lines = (ROOT / "pyproject.toml").read_text().splitlines()
    assert len([line for line in lines if line in (pattern, replacement)]) == 1
    assert '/project/.tld/toolkit.yaml"' not in text


def judge_script():
    steps_ = load("verify-runner-suite.yml")["jobs"]["suite"]["steps"]
    run = next(s["run"] for s in steps_ if s.get("name") == "Report and judge the run")
    return re.search(r"<<'PY'\n(.*?)\n\s*PY\n", run, re.S).group(1)


def expected_skips():
    skips = {}
    for line in (ROOT / "tests/fixtures/verify-runner/expected-skips.txt").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            count, _, rest = line.partition(" ")
            skips[rest] = skips.get(rest, 0) + int(count)
    return skips


def section(passed, skipped, deselected, skips, failed=0, errors=0):
    """One command's output: its SKIPPED lines and the summary line pytest -q prints."""
    out = ["\n=== command ended: passed exit 0"]
    out += [f"SKIPPED [{n}] {key.partition(': ')[0]}:12: {key.partition(': ')[2]}" for key, n in skips.items()]
    parts = ([f"{failed} failed"] if failed else []) + [f"{passed} passed"] + ([f"{skipped} skipped"] if skipped else []) \
        + ([f"{deselected} deselected"] if deselected else []) + ([f"{errors} error"] if errors else [])
    return "\n".join(out) + f"\n{', '.join(parts)} in 99.00s (0:01:39)\n"


def judge(tmp_path, *sections, status="0"):
    (tmp_path / "suite-output.txt").write_text("".join(sections))
    env = {**os.environ, "RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
           "SUITE_STATUS": status, "SUITE_SECONDS": "1"}
    return subprocess.run([sys.executable, "-I", "-c", judge_script()], cwd=ROOT, env=env, capture_output=True, text=True)


def pair():
    """A correct pair: run 1 the fast tier (450 tests left out), run 2 the full suite, the listed skips in both."""
    skips = expected_skips()
    total = sum(skips.values())
    run1 = {"passed": 9500, "skipped": total, "deselected": 450, "skips": dict(skips)}
    run2 = {"passed": 9500 + 450, "skipped": total, "deselected": 0, "skips": dict(skips)}
    return run1, run2


OTHER_COMMAND = "\n=== command ended: passed exit 0\nprofile ok\n"


def run_pair(tmp_path, run1=None, run2=None, status="0"):
    one, two = pair()
    one.update(run1 or {})
    two.update(run2 or {})
    return judge(tmp_path, section(**one), OTHER_COMMAND, section(**two), status=status)


def error_lines(result):
    return [line for line in result.stdout.splitlines() if line.startswith("::error::")]


def test_the_runner_suite_workflow_judges_each_tier(tmp_path):
    ok = run_pair(tmp_path)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    # the fast tier may skip less than the list
    skips = expected_skips()
    key = next(iter(skips))
    skips[key] -= 1
    total = sum(skips.values())
    fast = run_pair(tmp_path, run1={"skips": skips, "skipped": total, "deselected": 451})
    assert fast.returncode == 0, fast.stdout + fast.stderr


def test_the_runner_suite_workflow_accepts_a_fast_tier_without_a_deselected_count(tmp_path):
    """Under xdist workers pytest prints no deselected count: the totals cannot be compared, the rest still is."""
    result = run_pair(tmp_path, run1={"deselected": 0})
    assert result.returncode == 0, result.stdout + result.stderr


def bad_cases():
    skips = expected_skips()
    key, total = next(iter(skips)), sum(skips.values())
    unlisted = {"tests/core/test_nothing.py: not listed": 1}
    short = {**skips, key: skips[key] - 1}
    return {
        "unlisted skip in run 1": {"run1": {"skips": {**skips, **unlisted}, "skipped": total + 1, "deselected": 449}},
        "listed skip too often in run 1": {"run1": {"skips": {**skips, key: skips[key] + 1}, "skipped": total + 1,
                                                    "deselected": 449}},
        "missing skip in run 2": {"run2": {"skips": short, "skipped": total - 1, "passed": 9951}},
        "skip count differs from the summary": {"run2": {"skipped": total + 1, "passed": 9949}},
        "run 1 under 9400": {"run1": {"passed": 9399, "deselected": 551}},
        "run 2 under 9900": {"run1": {"passed": 9449, "deselected": 450}, "run2": {"passed": 9899}},
        "unequal totals": {"run2": {"passed": 9999}},
        "unlisted skip in run 2": {"run2": {"skips": {**skips, **unlisted}, "skipped": total + 1, "passed": 9949}},
        "failed in run 1": {"run1": {"failed": 1}},
        "error in run 2": {"run2": {"errors": 1}},
        "suite status 1": {"status": "1"},
    }


@pytest.mark.parametrize("case", sorted(bad_cases()))
def test_the_runner_suite_workflow_judges_each_tier_and_rejects(tmp_path, case):
    result = run_pair(tmp_path, **bad_cases()[case])
    assert result.returncode == 1, result.stdout + result.stderr
    assert error_lines(result) and "Traceback" not in result.stdout + result.stderr


@pytest.mark.parametrize("case, message", [("run 1 under 9400", "run 1: fewer than 9400 tests passed"),
                                            ("run 2 under 9900", "run 2: fewer than 9900 tests passed")])
def test_the_runner_suite_workflow_rejects_a_run_under_its_floor_with_the_floor_message(tmp_path, case, message):
    """The totals stay consistent, so only the floor can fail the run."""
    result = run_pair(tmp_path, **bad_cases()[case])
    assert error_lines(result) == [f"::error::{message}"], result.stdout


def test_the_runner_suite_workflow_names_the_failed_tests(tmp_path):
    one, two = pair()
    two.update(failed=1, passed=two["passed"] - 1)
    failing = section(**two) + "FAILED tests/core/test_x.py::test_y - AssertionError\n"
    result = judge(tmp_path, section(**one), failing)
    assert "suite run 2: FAILED tests/core/test_x.py::test_y - AssertionError" in result.stdout.splitlines()
    assert result.returncode == 1


@pytest.mark.parametrize("count", [1, 3])
def test_the_runner_suite_workflow_judges_each_tier_and_rejects_a_wrong_number_of_runs(tmp_path, count):
    run1, run2 = pair()
    one, two = section(**run1), section(**run2)
    result = judge(tmp_path, *([one] if count == 1 else [one, two, two]))
    assert result.returncode == 1 and "found %d" % count in "".join(error_lines(result))
    assert "Traceback" not in result.stdout + result.stderr
